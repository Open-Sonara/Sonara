/**
 * Types for the Phase 1 API contract (docs/API.md). Field names match the
 * JSON wire format exactly.
 */

import type { FlowSettings } from "@/lib/flow/types";
import type { Availability, RootStorage, StorageBackgroundSettings, StorageCacheSettings, StorageProtectionSettings, StorageSettings, StorageStreamingSettings } from "@/lib/storage/types";

export type ISODateTime = string;
export type UUID = string;

export interface Paginated<T> {
  items: T[];
  next_cursor: string | null;
}

export interface ItemList<T> {
  items: T[];
}

// ---------------------------------------------------------------------------
// Errors

export interface ApiErrorBody {
  error: {
    code: string;
    message: string;
    details?: { fields?: Record<string, string[]> } & Record<string, unknown>;
    request_id?: string;
  };
}

// ---------------------------------------------------------------------------
// Permissions and roles

export const PERMISSIONS = [
  "library.view",
  "library.stream",
  "library.manage",
  "library.scan",
  "inbox.upload",
  "metadata.edit",
  "playlists.create",
  "imports.create",
  "acquisition.request",
  "acquisition.approve",
  "acquisition.manage",
  "users.manage",
  "system.view",
  "system.manage",
  "audit.view",
  // Phase 29 (Sonara Flow): personal workflows; system workflows, everyone's runs and the flow settings.
  "flow.use",
  "flow.manage",
  // Phase 31 (Sonara Storage): storage locations, providers, routing, the cache, migrations and replication.
  "storage.manage",
  // Phase 35 (Sonara Collections): personal collections and monitoring; shared and system collections, profiles.
  "collections.use",
  "collections.manage",
  // Phase 36 (Sonara Quality): see quality, keep personal profiles and request upgrades; shared profiles,
  // assignments, approvals, reviews and backups of replaced assets.
  "quality.use",
  "quality.manage",
  // Phase 38 (Sonara Migration): bring your own data from other apps; servers, folders, media, other people's data,
  // destructive steps, rollback of any migration and the migration settings.
  "migration.use",
  "migration.manage",
  // Phase 39 (Subsonic apps): app passwords and Subsonic API keys for apps that speak the OpenSubsonic API (/rest).
  "subsonic.use",
  // Phase 40 (Sonara Vault): your own recycle bin, revisions and restores; library restores and protected-operation
  // reviews; destinations, policies, keys, settings and instance restores.
  "vault.use",
  "vault.restore",
  "vault.manage",
  // Phase 42 (Sonara Blend): create Blends (being invited, voting and looking need only library.stream).
  "blend.use",
  // Phase 43 (Sonara Insights): make dashboards, reports, exports and shares (one's own numbers need only library.stream).
  "insights.use",
  // Phase 44 (Sonara Visualizer): make, import and share presets, overlays, displays, lights (looking and one's own
  // settings need only library.stream).
  "visualizer.use",
] as const;

export type Permission = (typeof PERMISSIONS)[number];

export type RoleCode = "admin" | "library_manager" | "user" | "restricted";

export interface Role {
  /** Phase 34 (absent on older servers): role allowances name the role by id. */
  id?: UUID;
  code: RoleCode | string;
  name: string;
  description: string;
  permissions: string[];
}

// ---------------------------------------------------------------------------
// Users, sessions, preferences

export interface User {
  id: UUID;
  username: string;
  display_name: string;
  email: string | null;
  is_active: boolean;
  roles: string[];
  permissions: string[];
  history_enabled: boolean;
  /** Two-factor sign-in is on. */
  two_factor_enabled?: boolean;
  /** True when an administrator set the address; false after the user changed it themselves. */
  email_verified?: boolean;
  /** False for single sign-on accounts that never set a password. */
  password_set?: boolean;
  restrictions?: UserRestrictions;
  created_at: ISODateTime;
  last_login_at: ISODateTime | null;
}

/** Content restrictions an administrator sets; enforced by the server. */
export interface UserRestrictions {
  hide_explicit: boolean;
  /** Empty = every library folder. */
  library_root_ids: UUID[];
}

export type ThemeMode = "dark" | "light" | "system";
/** Phase 34 adds "lossless": lossless files stay lossless (FLAC when the client can't play their codec); lossy files play as they are. */
export type StreamingQuality = "original" | "lossless" | "high" | "standard" | "data_saver" | "custom";

export interface Preferences {
  theme: ThemeMode;
  accent_color: string | null;
  /** Phase 25: an installed theme (`GET /themes`); null for Sonara’s own colors. Left unchanged when not sent. */
  theme_id?: string | null;
  streaming_quality: StreamingQuality;
  custom_bitrate_kbps: number | null;
  /** Phase 34: custom quality's codec (null: the server's). Kept when a PUT leaves it out. */
  custom_codec?: TranscodeCodec | null;
  /** Phase 34: the quality on remote connections (null: the same as streaming_quality). Kept when a PUT leaves it out. */
  remote_streaming_quality?: StreamingQuality | null;
  remote_custom_bitrate_kbps?: number | null;
  remote_custom_codec?: TranscodeCodec | null;
  /** Phase 13: IANA zone for Rewind days (null = UTC). Kept when a PUT leaves it out. */
  timezone?: string | null;
  preferences: Record<string, unknown>;
}

// Phase 32: the equalizer (see lib/player/eq.ts for the model and its limits).
export type EqBandType = "peaking" | "lowshelf" | "highshelf" | "lowpass" | "highpass" | "notch";

/** One filter: frequency in Hz (20–20000), gain in dB (±24, for peaks and shelves), Q (0.1–20; shelves keep it but browsers use a fixed slope). */
export interface EqBand {
  type: EqBandType;
  freq: number;
  gain: number;
  q: number;
  enabled: boolean;
}

/** Bands in the order they're applied (up to 16) and a preamp in dB (−24 to +12). */
export interface EqChain {
  bands: EqBand[];
  preamp_db: number;
}

export interface EqPreset extends EqChain {
  id: UUID;
  name: string;
  created_at: ISODateTime;
  updated_at: ISODateTime;
}

/** `replace`: the song's EQ instead of the default; `layer`: the default EQ, then the song's. */
export type TrackEqMode = "replace" | "layer";

export interface TrackEq extends EqChain {
  track_id: UUID;
  mode: TrackEqMode;
  updated_at: ISODateTime;
}

export interface TrackEqItem {
  track: ApiTrack;
  eq: TrackEq;
}

export interface TrackEqPage {
  items: TrackEqItem[];
  next_cursor: string | null;
  total: number;
}

export interface SessionInfo {
  id: UUID;
  expires_at: ISODateTime;
}

/** Server-wide switches the client needs (GET /auth/me, and since Phase 26 every session response). */
export interface SessionFeatures {
  offline_downloads: boolean;
  webhooks: boolean;
  single_sign_on: boolean;
  demo?: DemoFeatures | null;
  /** Phase 43: what `POST /playback/events` understands: 2 = the optional fields, batches and diagnostics. */
  playback_events?: number;
  /** Phase 44 (absent on older servers): Sonara Visualizer is on for this server and for you. */
  visualizer?: boolean;
}

export interface SessionResponse {
  user: User;
  preferences: Preferences;
  csrf_token: string;
  session: SessionInfo;
  token: string | null;
  /** Older servers leave it out. */
  features?: SessionFeatures;
}

export type MeResponse = Omit<SessionResponse, "token">;

/** Phase 26: what a guest of a demo server can't do, keyed by feature (`uploads`, `account`…) → a description. */
export type DemoRestrictions = Record<string, string>;

/** `GET /auth/demo` (public). */
export interface DemoInfo {
  enabled: boolean;
  guest_hours: number | null;
  restricted: DemoRestrictions;
}

/** `features.demo` of `GET /auth/me`: null unless demo mode is on. */
export interface DemoFeatures {
  /** True for temporary guest accounts; false for the operator's own accounts. */
  guest: boolean;
  expires_at: ISODateTime | null;
  guest_hours: number;
  /** Empty for the operator's own accounts. */
  restricted: DemoRestrictions;
  /** The demo playlist (SONARA_DEMO_PLAYLIST), once it's set up and shown to everyone. */
  playlist?: { id: UUID; name: string | null } | null;
  /** Administrators only: whether the demo playlist could be set up, and why not. */
  playlist_status?: { state: "off" | "waiting" | "error" | "ready" | "unknown"; message?: string; playlist_id?: UUID; name?: string };
}

export interface UserSession {
  id: UUID;
  user_agent: string | null;
  ip_address: string | null;
  created_at: ISODateTime;
  last_seen_at: ISODateTime;
  expires_at: ISODateTime;
  current: boolean;
}

export interface LoginRequest {
  username: string;
  password: string;
  remember?: boolean;
  issue_token?: boolean;
}

export interface RegisterRequest {
  username: string;
  password: string;
  display_name: string | null;
  email: string | null;
  invite_token: string | null;
}

export interface ChangePasswordRequest {
  /** Omitted when the account has no password yet (single sign-on). */
  current_password?: string;
  new_password: string;
}

export interface UpdateMeRequest {
  display_name?: string;
  email?: string | null;
  history_enabled?: boolean;
}

/** The account a claim invitation (Phase 38) takes over: an inactive account an administrator set up for someone. */
export interface InviteClaim {
  username: string;
  display_name: string;
  /** A migration set the account up with data imported from another app. */
  imported: boolean;
}

export interface InviteCheck {
  valid: boolean;
  role: string | null;
  email: string | null;
  expires_at: ISODateTime | null;
  /** Set for a valid claim invitation only (absent from servers before Phase 38). */
  claim?: InviteClaim | null;
}

// ---------------------------------------------------------------------------
// Administration

export interface UserRef {
  id: UUID;
  username: string;
}

export interface CreateUserRequest {
  username: string;
  password: string;
  display_name: string | null;
  email: string | null;
  roles: string[];
}

export interface UpdateUserRequest {
  display_name?: string;
  email?: string | null;
  is_active?: boolean;
  roles?: string[];
  password?: string;
  restrictions?: UserRestrictions;
}

export type InviteStatus = "pending" | "used" | "expired" | "revoked";

export interface Invite {
  id: UUID;
  role: string;
  email: string | null;
  created_by: UserRef | null;
  created_at: ISODateTime;
  expires_at: ISODateTime;
  used_at: ISODateTime | null;
  used_by: UserRef | null;
  revoked_at: ISODateTime | null;
  status: InviteStatus;
}

export interface CreateInviteRequest {
  role: string;
  email: string | null;
  expires_in_hours: number;
}

export interface CreateInviteResponse {
  invite: Invite;
  token: string;
  path: string;
}

export interface AuditLogEntry {
  id: UUID;
  actor: UserRef | null;
  action: string;
  target_type: string | null;
  target_id: string | null;
  ip_address: string | null;
  details: Record<string, unknown> | null;
  created_at: ISODateTime;
}

// ---------------------------------------------------------------------------
// System

export interface SystemInfo {
  name: string;
  version: string;
  api_version: string;
  setup_completed: boolean;
  registration_open: boolean;
  server_time: ISODateTime;
  /** Maintenance mode, for the sign-in page. */
  maintenance?: { enabled: boolean; message: string };
}

export type ServiceStatus = "ok" | "degraded" | "down";

export interface ServiceHealth {
  status: ServiceStatus;
  latency_ms?: number | null;
  last_heartbeat_at?: ISODateTime | null;
  detail: string | null;
}

export interface ServicesHealth {
  database: ServiceHealth;
  redis: ServiceHealth;
  worker: ServiceHealth;
  scheduler: ServiceHealth;
  [service: string]: ServiceHealth;
}

export interface StorageUsage {
  label: string;
  path: string;
  total_bytes: number;
  free_bytes: number;
  used_bytes: number;
}

export interface SystemStatus {
  version: string;
  started_at: ISODateTime;
  services: ServicesHealth;
  storage: StorageUsage[];
}

export type IntegrationStatus = "unavailable" | "not_configured" | "configured" | "error";

export interface Integration {
  id: string;
  name: string;
  description: string;
  available: boolean;
  available_in: string | null;
  configured: boolean;
  status: IntegrationStatus;
}

// ---------------------------------------------------------------------------
// Setup

export type SetupStepKey = "admin" | "library" | "audio" | "integrations" | "background";

export interface SetupStatus {
  completed: boolean;
  admin_exists: boolean;
  requires_setup_token: boolean;
  steps: Record<SetupStepKey, boolean>;
}

export interface SetupAdminRequest {
  username: string;
  password: string;
  display_name: string;
  email: string | null;
  setup_token: string | null;
}

export interface SetupSummary {
  library_roots: LibraryRoot[];
  settings: AllSettings;
  integrations: Integration[];
  services: ServicesHealth;
}

// ---------------------------------------------------------------------------
// Settings

export const AUDIO_FORMATS = ["flac", "alac", "wav", "opus", "ogg", "m4a", "aac", "mp3"] as const;
export type AudioFormat = (typeof AUDIO_FORMATS)[number];

export type TranscodeCodec = "opus" | "aac" | "mp3";
export type ServerStreamingQuality = Exclude<StreamingQuality, "custom">;

export interface AudioSettings {
  preferred_formats: AudioFormat[];
  default_streaming_quality: ServerStreamingQuality | StreamingQuality;
  /** Phase 34: the default on remote connections (null: the same as default_streaming_quality). */
  default_remote_streaming_quality?: ServerStreamingQuality | null;
  transcoding: {
    enabled: boolean;
    codec: TranscodeCodec;
    high_kbps: number;
    standard_kbps: number;
    data_saver_kbps: number;
    /** Phase 8: cap for the transcode cache (1–10000 GB). */
    cache_limit_gb?: number;
  };
  storage_limit_gb: number | null;
  /** Lets the web app keep tracks in the browser for offline listening. */
  offline_downloads?: boolean;
}

export interface LibrarySettings {
  organization_template: string;
  /** Phase 33: a version type's slug → the folder template its recordings use (organizing, downloads, the Inbox). */
  version_templates?: Record<string, string>;
  excluded_patterns: string[];
  enrichment: {
    enabled: boolean;
    providers: string[];
    fetch_artwork: boolean;
    prefer_embedded_artwork: boolean;
  };
}

export type PlaylistSyncDefault = "hourly" | "every_6_hours" | "every_12_hours" | "daily" | "weekly" | "manual";

export interface BackgroundSettings {
  scan_enabled: boolean;
  scan_interval_minutes: number;
  watch_filesystem: boolean;
  playlist_sync_default: PlaylistSyncDefault;
  download_concurrency: number;
  metadata_refresh_days: number;
  auto_categorize: boolean;
  maintenance_enabled: boolean;
  maintenance_hour: number;
}

export interface AccountSettings {
  public_registration: boolean;
  default_role: "user" | "restricted";
}

export interface AllSettings {
  audio: AudioSettings;
  library: LibrarySettings;
  background: BackgroundSettings;
  accounts: AccountSettings;
}

export type SettingsGroup = keyof AllSettings;

// ---------------------------------------------------------------------------
// Library roots

export interface RootHealth {
  exists: boolean;
  readable: boolean;
  writable: boolean;
  free_bytes: number | null;
  total_bytes: number | null;
}

export interface LibraryRoot {
  id: UUID;
  name: string;
  path: string;
  read_only: boolean;
  managed: boolean;
  enabled: boolean;
  excluded_patterns: string[];
  created_at: ISODateTime;
  updated_at: ISODateTime;
  last_scan_started_at: ISODateTime | null;
  last_scan_completed_at: ISODateTime | null;
  health: RootHealth;
  /** Phase 31: where the folder's files are stored (absent on servers before Sonara Storage). */
  storage?: RootStorage | null;
}

export interface CreateLibraryRootRequest {
  name: string;
  path: string;
  read_only: boolean;
  managed: boolean;
  enabled: boolean;
  excluded_patterns: string[];
  create: boolean;
}

export type UpdateLibraryRootRequest = Partial<
  Pick<LibraryRoot, "name" | "read_only" | "managed" | "enabled" | "excluded_patterns">
>;

export interface BrowseEntry {
  name: string;
  path: string;
  readable: boolean;
  writable: boolean;
}

export interface BrowseResponse {
  path: string | null;
  parent: string | null;
  bases: string[];
  entries: BrowseEntry[];
}

export interface SettingsLimits {
  max_download_concurrency: number;
  worker_concurrency: number;
}

// ---------------------------------------------------------------------------
// Library scanning

export type ScanKind = "incremental" | "full";
export type ScanState = "queued" | "running" | "completed" | "failed" | "cancelled";
export type ScanTrigger = "manual" | "scheduled" | "setup" | "root_added" | "watch" | "migration";

export interface Scan {
  id: UUID;
  root: { id: UUID; name: string } | null;
  kind: ScanKind;
  state: ScanState;
  trigger: ScanTrigger | string;
  files_seen: number;
  files_added: number;
  files_updated: number;
  files_unchanged: number;
  files_missing: number;
  /** Phase 38: files found at a new path and kept with their history (move and rename detection). */
  files_moved?: number;
  errors: number;
  error_samples: { path: string; error: string }[];
  message: string | null;
  created_at: ISODateTime;
  started_at: ISODateTime | null;
  finished_at: ISODateTime | null;
}

export interface LibraryStats {
  tracks: number;
  albums: number;
  artists: number;
  duration_ms: number;
  size_bytes: number;
  missing_files: number;
  unreadable_files: number;
}

// ---------------------------------------------------------------------------
// Browsing

export interface NamedRef {
  id: UUID;
  name: string;
}

export type Playability = "native" | "some_browsers" | "requires_transcoding";

export interface TrackFormat {
  codec: string;
  container: string | null;
  bitrate_kbps: number | null;
  sample_rate_hz: number | null;
  bit_depth: number | null;
  channels: number | null;
  lossless: boolean;
  size_bytes: number | null;
  playability: Playability;
}

/** A track as returned by the API (distinct from the player's Track). */
export interface ApiTrack {
  id: UUID;
  title: string;
  artists: NamedRef[];
  album: { id: UUID; title: string } | null;
  album_artist: NamedRef | null;
  duration_ms: number;
  track_number: number | null;
  disc_number: number | null;
  year: number | null;
  explicit: boolean | null;
  version_tags: string[];
  artwork_url: string | null;
  stream_url: string;
  added_at: ISODateTime;
  /** Null for parts of a compilation (Phase 20): they own no file. */
  format: TrackFormat | null;
  liked?: boolean;
  /** Phase 6a: the track's genres (user's choice when locked, else every automatic source). */
  genres?: GenreRef[];
  /** Phase 7a: the viewer's 1–5 rating, or null. */
  rating?: number | null;
  /** Phase 8: gain for volume normalization (null when unknown). */
  loudness?: TrackLoudness | null;
  /** Phase 8: what lyrics are stored, without a request. */
  lyrics?: TrackLyricsState;
  /** Phase 18: what kind of version this recording is (slugs), and the song it performs. */
  version_types?: string[];
  composition_id?: string | null;
  /** Phase 16: a music video is linked. */
  has_video?: boolean;
  /** Phase 20: a part of a compilation that plays this span of another track's file. */
  segment?: TrackSegment | null;
  /** Phase 31: whether the file can be read now. Absent on servers that store everything locally. */
  availability?: Availability;
  /** Phase 33: the title where the file came from (a video title), when it differs from the title. */
  source_title?: string | null;
  /**
   * Phase 34: the original file's stable media key, `<audio file id>.<content version>.orig`. Changes when the file's
   * content changes; never a URL. Compare `mediaSource(key)` (the first two parts) with a stored copy's key.
   */
  media_key?: string;
}

export interface TrackLoudness {
  track_gain_db: number | null;
  album_gain_db: number | null;
  /** Linear sample peak (1.0 = full scale). */
  peak: number | null;
  lufs: number | null;
  source: string;
}

export type TrackLyricsState = "unknown" | "available" | "synced" | "none";

export interface GenreRef {
  id: UUID;
  name: string;
  slug: string;
}

export interface Album {
  id: UUID;
  title: string;
  artist: NamedRef | null;
  year: number | null;
  album_type: string | null;
  compilation: boolean;
  track_count: number;
  duration_ms: number;
  artwork_url: string | null;
  added_at: ISODateTime;
}

export interface ArtworkColors {
  primary: string | null;
  vivid: string | null;
  palette: string[];
}

/** A signed link to a cover that works without signing in; `absolute` when the server knows its public address. */
export interface PublicArtworkLink {
  url: string;
  absolute: boolean;
}

export interface AlbumDetail extends Album {
  release_date: string | null;
  label: string | null;
  total_discs: number | null;
  artwork_colors: ArtworkColors | null;
  tracks: ApiTrack[];
  /** Phase 33: recordings on this album that are other albums' tracks (a duplicate merge kept them here). */
  appearances?: AlbumAppearance[];
}

export interface AlbumAppearance {
  track: ApiTrack;
  disc_number: number | null;
  track_number: number | null;
  /** merge: a duplicate merge folded this album's copy into the track. */
  source: "merge" | (string & {});
}

export interface Artist {
  id: UUID;
  name: string;
  album_count: number;
  track_count: number;
  artwork_url: string | null;
}

export interface ArtistDetail extends Artist {
  biography: string | null;
  albums: Album[];
  appears_on: Album[];
  tracks: ApiTrack[];
}

export interface SearchResults {
  query: string;
  tracks: ApiTrack[];
  albums: Album[];
  artists: Artist[];
  /** The best result of any kind (also in its own list): what's named exactly that, or what you play most. */
  top?: { kind: "track" | "album" | "artist"; id: UUID } | null;
}

export type AlbumSort = "title" | "added" | "year" | "artist";
export type TrackSort = "title" | "added";

// ---------------------------------------------------------------------------
// Playlists

export type PlaylistVisibility = "private" | "authenticated" | "shared";

/** A user as playlists show them (owner, member, who added an entry, activity actor). */
export interface PlaylistPerson {
  id: UUID;
  username: string;
  display_name: string;
}

export type PlaylistRole = "owner" | "collaborator" | "viewer" | "public";

/** What the signed-in user can do with a playlist. */
export interface PlaylistAccess {
  role: PlaylistRole;
  can_edit: boolean;
  can_share: boolean;
  can_add: boolean;
  can_remove: boolean;
  can_remove_own: boolean;
  can_reorder: boolean;
}

export interface Playlist {
  id: UUID;
  name: string;
  description: string;
  kind: string;
  folder_id: UUID | null;
  visibility: PlaylistVisibility;
  collaborative: boolean;
  owner: PlaylistPerson;
  is_owner: boolean;
  access: PlaylistAccess;
  member_count: number;
  entry_count: number;
  duration_ms: number;
  version: number;
  artwork_url: string | null;
  cover_urls: string[];
  created_at: ISODateTime;
  updated_at: ISODateTime;
}

export interface PlaylistFolder {
  id: UUID;
  name: string;
  parent_id: UUID | null;
  depth: number;
  position: string;
}

export interface PlaylistsResponse {
  folders: PlaylistFolder[];
  playlists: Playlist[];
  liked_count: number;
}

export interface PlaylistEntry {
  id: UUID;
  position: string;
  added_at: ISODateTime;
  added_by: UUID | null;
  added_by_user: PlaylistPerson | null;
  track: ApiTrack | null;
  unavailable_title: string | null;
  unavailable_artist: string | null;
  /** Phase 27: a slot naming a recording found outside the library; it fills in once the music is imported. */
  external?: { recording_id: UUID; title: string; artists: string[]; album: string | null; artwork_url: string | null; preview_url: string | null; links: ExternalLink[] } | null;
}

export type PlaylistEntrySort = "position" | "title" | "artist" | "album" | "duration" | "added";

export interface CreatePlaylistRequest {
  name: string;
  description?: string;
  folder_id?: UUID | null;
  visibility?: PlaylistVisibility;
  track_ids?: UUID[];
}

export interface UpdatePlaylistRequest {
  name?: string;
  description?: string;
  folder_id?: UUID | null;
  visibility?: PlaylistVisibility;
  expected_version?: number;
}

export interface AddTracksRequest {
  track_ids?: UUID[];
  album_id?: UUID;
  artist_id?: UUID;
  playlist_id?: UUID;
  before_entry_id?: UUID;
  after_entry_id?: UUID;
  skip_duplicates?: boolean;
  expected_version?: number;
}

export interface AddTracksResponse {
  added: number;
  skipped_duplicates: number;
  entry_ids: UUID[];
  playlist: Playlist;
}

export interface ReorderRequest {
  entry_ids: UUID[];
  before_entry_id?: UUID | null;
  after_entry_id?: UUID | null;
  expected_version?: number;
}

export type ExportFormat = "m3u8" | "json" | "csv";

// ---------------------------------------------------------------------------
// Favorites, queue, history

export type FavoriteType = "track" | "album" | "artist" | "playlist";

export interface FavoriteTrackItem {
  liked_at: ISODateTime;
  track: ApiTrack;
}

export type RepeatModeApi = "off" | "all" | "one";

export interface QueueContext {
  type: string;
  id: string | null;
}

export interface PlaybackQueue {
  tracks: ApiTrack[];
  current_index: number;
  position_ms: number;
  shuffle: boolean;
  repeat_mode: RepeatModeApi;
  context: QueueContext | null;
  version: number;
  updated_at: ISODateTime;
  /** Phase 43: what put each track there, in `tracks`' order (absent on older servers). */
  sources?: QueueEntrySource[];
}

/** `context` (the list that was played), `user`, or what started the track as plays name it: `autoplay`, `mix:daily-1`. */
export type QueueEntrySource = string;

export interface PutQueueRequest {
  track_ids: UUID[];
  current_index: number;
  position_ms: number;
  shuffle: boolean;
  repeat_mode: RepeatModeApi;
  context?: QueueContext | null;
  expected_version?: number;
  /** One per track id. Only for servers with `features.playback_events` 2 or more. */
  sources?: QueueEntrySource[];
}

export interface PatchQueueRequest {
  current_index?: number;
  position_ms?: number;
  shuffle?: boolean;
  repeat_mode?: RepeatModeApi;
  expected_version?: number;
}

export interface PlaybackEventRequest {
  client_event_id: string;
  track_id: UUID;
  started_at: ISODateTime;
  played_ms: number;
  final: boolean;
  context?: QueueContext | null;

  // From here on only for servers with `features.playback_events` 2 or more (Phase 43).
  schema_version?: number;
  /** This device's clock when it sends the report: the server corrects a wrong one. */
  client_time?: ISODateTime;
  /** This device's clock when the play last moved. */
  ended_at?: ISODateTime;
  client?: string;
  device_id?: UUID;
  source_kind?: string;
  source_ref?: string;
  /** Time at the clock while it played. */
  wall_ms?: number;
  /** Distinct parts of the track heard. */
  covered_ms?: number;
  /** How long its end went on under the next song. */
  crossfade_ms?: number;
  start_position_ms?: number;
  end_position_ms?: number;
  /** Average over the play. */
  speed?: number;
  offline?: boolean;
  shuffle?: boolean;
  repeat_mode?: RepeatModeApi;
  /** The `client_event_id` of the part before (another device, or this page before a reload). */
  continues?: string;
  /** Over here, but it may go on elsewhere. */
  interrupted?: boolean;
  pauses?: number;
  seeks?: number;
}

export interface PlaybackEventResponse {
  recorded: boolean;
  counted: boolean;
  completed: boolean;
  skipped: boolean;
  /** Why it wasn't recorded: `history_off`, `shared` (only passed on to the person's services: go on), `deleted`. */
  reason?: string | null;
}

export interface PlaybackEventBatchRequest {
  client_time: ISODateTime;
  /** At most 100. */
  events: PlaybackEventRequest[];
}

export interface PlaybackEventBatchResponse {
  /** One per event, in their order. None is worth sending again. */
  results: { client_event_id: string | null; status: "recorded" | "duplicate" | "refused"; reason?: string | null }[];
}

export type PlaybackErrorCode = "network" | "decode" | "not_supported" | "not_found" | "denied" | "unavailable" | "stalled" | "other";

/** `POST /playback/diagnostics`: how playing a song went, without saying which. */
export interface PlaybackDiagnosticsRequest {
  client: string;
  delivery: "stream" | "offline";
  startup_ms?: number;
  stalls?: number;
  stalled_ms?: number;
  errors?: PlaybackErrorCode[];
}

export interface HistoryItem {
  played_at: ISODateTime;
  played_ms: number;
  completed: boolean;
  track: ApiTrack;
  /** Phase 38: imported from another service (`imported_from` is the source's name). */
  imported?: boolean;
  imported_from?: string | null;
  /** False when the source didn't say how long it played (no listening time). */
  duration_known?: boolean;
  time_precision?: "second" | "minute" | "day";
}

// ---------------------------------------------------------------------------
// Phase 4: playlist imports

export type ImportState = "queued" | "matching" | "ready" | "applied" | "failed" | "cancelled";
export type ImportSourceType = "spotify" | "csv" | "json" | "m3u" | "text" | "youtube" | string;

export interface PlaylistImport {
  id: UUID;
  name: string;
  description: string;
  source_type: ImportSourceType;
  source_ref: string | null;
  state: ImportState;
  playlist_id: UUID | null;
  total: number;
  matched: number;
  review: number;
  unmatched: number;
  skipped: number;
  error: string | null;
  created_at: ISODateTime;
  finished_at: ISODateTime | null;
  /** Progress of the last "Find on YouTube" run, if any. */
  find?: ImportFindProgress | null;
  /** What was chosen at creation to happen once matching is done. */
  after_match?: ImportAfterMatch;
  /** Downloads requested by "download" on a YouTube playlist import (its own videos). */
  after_match_result?: { queued: number; already_present: number; not_authorized: number } | null;
  /** The folder the playlist goes into when it's created: one of yours, or a name found or made then. */
  folder_id?: UUID | null;
  folder_name?: string | null;
}

/** Where a new playlist goes: one of your folders, or a top-level folder by name (made if there's none yet). */
export interface FolderFields {
  folder_id?: UUID | null;
  folder_name?: string | null;
}

/** One-time imports: match only, then look for the missing tracks, or download them too. */
export type ImportAfterMatch = "match" | "find" | "download";

export interface ImportFindProgress {
  total: number;
  done: number;
  found: number;
  queued: number;
  not_authorized: number;
  download: boolean;
  finished?: boolean;
  requested_by?: UUID;
  /** Started by itself after matching (the import's after_match choice). */
  auto?: boolean;
}

export interface FoundCandidate {
  url: string;
  title: string;
  artist: string | null;
  channel: string | null;
  duration_s: number | null;
  score: number;
  factors: MatchFactors;
}

export type ImportEntryStatus = "matched" | "review" | "unmatched" | "rejected" | "skipped" | "pending";
export type ImportDecision = "auto" | "review" | "manual" | "user" | "file" | "acquired" | string;

/** Per-factor match evidence: similarities are 0–1; flags explain penalties. */
export interface MatchFactors {
  /** Present for identifier matches. */
  identifier?: "isrc" | "musicbrainz" | "file_path" | string;
  title?: number;
  artist?: number;
  album?: number;
  duration?: number;
  duration_delta_s?: number | null;
  version_mismatch?: string[];
  edition_mismatch?: string[] | boolean;
  explicit_mismatch?: boolean;
  fuzzy_title?: boolean;
  [key: string]: unknown;
}

export interface ImportCandidate {
  score: number;
  factors: MatchFactors;
  track: ApiTrack;
}

export interface ImportEntry {
  id: UUID;
  position: number;
  title: string;
  artists: string[];
  album: string | null;
  duration_ms: number | null;
  isrc: string | null;
  source_url: string | null;
  status: ImportEntryStatus;
  decision: ImportDecision | null;
  score: number | null;
  factors: MatchFactors;
  track: ApiTrack | null;
  candidates: ImportCandidate[];
  /** Best YouTube result when its score reaches the review threshold. */
  found_url?: string | null;
  found_score?: number | null;
  /** YouTube results scored against this entry, best first. */
  found_candidates?: FoundCandidate[];
}

export type ImportDecisionAction = "accept" | "select" | "reject" | "skip";

export interface AcquireResult {
  queued: number;
  already_present: number;
  not_authorized: number;
  jobs: Download[];
}

// ---------------------------------------------------------------------------
// Phase 4: acquisition

export type SourceScope = "video" | "track" | "playlist" | "channel" | "provider";
/** Services whose downloads can be authorized (Phase 23 adds Jamendo, the Internet Archive and feeds). */
export type AcquisitionProvider = "youtube" | "jamendo" | "internet_archive" | "soundcloud" | "feeds";

export interface AuthorizedSource {
  id: UUID;
  provider: AcquisitionProvider | (string & {});
  scope_type: SourceScope;
  /** `*` for a provider-wide grant. */
  scope_value: string | null;
  label: string;
  notes: string;
  created_at: ISODateTime;
}

export interface CreateSourceRequest {
  scope_type: SourceScope;
  url?: string;
  /** With `scope_type: "provider"`: which service to authorize entirely. */
  provider?: AcquisitionProvider;
  label?: string;
  notes?: string;
  confirm_all?: boolean;
}

/** YouTube reports yt-dlp's state; Jamendo, the Internet Archive and feeds report `name` and `available`. */
export interface AcquisitionProviderStatus {
  provider: string;
  status?: "ok" | "degraded" | "down" | string;
  yt_dlp_version?: string | null;
  js_runtime?: string | null;
  name?: string;
  available?: boolean;
  /** Why it can't be used now (e.g. missing credentials). */
  reason?: string | null;
}

export interface AcquisitionStatus {
  enabled: boolean;
  paused: boolean;
  require_approval: boolean;
  /** The destination library's name. */
  destination: string | null;
  destination_error: string | null;
  providers: AcquisitionProviderStatus[];
  counts: Record<string, number>;
}

export type DownloadState =
  | "queued"
  | "awaiting_approval"
  | "resolving"
  | "downloading"
  | "verifying"
  | "importing"
  | "completed"
  | "failed"
  | "cancelled"
  | "skipped";

export type FailureKind = "unavailable" | "policy" | "invalid" | "transient" | "disk_full" | "internal" | "cancelled";

export interface Download {
  id: UUID;
  state: DownloadState;
  failure_kind: FailureKind | null;
  provider: string;
  source_id: string | null;
  source_url: string;
  title: string | null;
  artist: string | null;
  uploader: string | null;
  duration_s: number | null;
  priority: number;
  progress: number | null;
  bytes_done: number | null;
  bytes_total: number | null;
  speed_bps: number | null;
  eta_s: number | null;
  attempts: number;
  max_attempts: number;
  next_attempt_at: ISODateTime | null;
  message: string | null;
  result_track_id: UUID | null;
  import_entry_id: UUID | null;
  target_playlist_id: UUID | null;
  created_at: ISODateTime;
  started_at: ISODateTime | null;
  finished_at: ISODateTime | null;
}

export interface DownloadsResponse {
  items: Download[];
  counts: Partial<Record<DownloadState, number>>;
  paused: boolean;
}

export interface AcquisitionSettings {
  enabled: boolean;
  paused: boolean;
  require_approval: boolean;
  destination_root_id: UUID | null;
  max_file_size_mb: number;
  min_duration_s: number;
  max_duration_s: number;
  min_free_space_gb: number;
  archive_open_license_only: boolean;
  /** People who may authorize sources download from any source they ask for. */
  admins_any_source: boolean;
}

export interface MatchingSettings {
  auto_threshold: number;
  review_threshold: number;
}

/** Every editable settings group (GET/PUT /settings/{group}). */
export interface SettingsGroups extends AllSettings {
  backups: BackupSettings;
  maintenance: MaintenanceSettings;
  notifications: NotificationServerSettings;
  oidc: OidcSettings;
  acquisition: AcquisitionSettings;
  matching: MatchingSettings;
  integrations: IntegrationSettings;
  metadata: MetadataSettings;
  analysis: AnalysisSettings;
  lyrics: LyricsSettings;
  recognition: RecognitionSettings;
  duplicates: DuplicateSettings;
  inbox: InboxSettings;
  videos: VideoSettings;
  versions: VersionsSettings;
  compilations: CompilationsSettings;
  discovery: DiscoverySettings;
  /** Phase 29: Sonara Flow limits and the emergency stop. */
  flow: FlowSettings;
  subscriptions: SubscriptionDefaults;
  /** Phase 31: Sonara Storage (storage.manage). */
  storage: StorageSettings;
  /** Phase 31: the local cache of remote media (storage.manage). */
  storage_cache: StorageCacheSettings;
  /** Phase 34: playback limits, proxied transfer bounds and abnormal usage detection (storage.manage). */
  storage_protection: StorageProtectionSettings;
  /** Phase 34: the background transfer manager (storage.manage). */
  storage_background: StorageBackgroundSettings;
  /** Phase 34: local networks and stored streaming variants (storage.manage). */
  storage_streaming: StorageStreamingSettings;
  /** Phase 39: Subsonic apps on /rest and the token sign-in (system.manage). */
  subsonic: SubsonicSettings;
  /** Phase 44: Sonara Visualizer (system.manage). */
  visualizer: VisualizerServerSettings;
}

/** Settings group `visualizer` (Phase 44, system.manage; docs/API.md "Visualizer"). */
export interface VisualizerServerSettings {
  /** Off: every `/visualizer` route but the settings answers 409 `visualizer_disabled`. */
  enabled: boolean;
  stored_analysis: boolean;
  stored_analysis_cache_mb: number;
  displays: boolean;
  overlays: boolean;
  external_streams: boolean;
  max_hz: number;
  lights_enabled: boolean;
  usage_statistics: boolean;
  max_presets: number;
  max_images: number;
}

/** Settings group `subscriptions` (system.manage): the schedule new subscriptions start with. */
export interface SubscriptionDefaults {
  default_schedule: SubscriptionSchedule;
  /** For `custom`. */
  default_cron: string | null;
}

export type AnySettingsGroup = keyof SettingsGroups;

// ---------------------------------------------------------------------------
// Phase 5: subscriptions (synchronized sources)

export type SubscriptionMode = "sync" | "snapshot" | "metadata_only";
/** `wishlist` (Phase 37, Sonara Watch): matched-nothing entries go to the owner's wishlist; needs no acquisition permission. */
export type SubscriptionAcquisitionMode = "none" | "manual_approval" | "automatic" | "wishlist";
export type SubscriptionSchedule = "hourly" | "every_6_hours" | "every_12_hours" | "daily" | "weekly" | "manual" | "custom";
export type RemovalPolicy = "unlink" | "keep";
export type SubscriptionEntryStatus =
  | "pending"
  | "matched"
  | "unmatched"
  | "acquiring"
  | "awaiting_approval"
  | "unavailable"
  | "filtered"
  | "failed"
  | "removed"
  /** Phase 37: on the owner's wishlist (the subscription's mode is `wishlist`). */
  | "wishlisted";

export interface Subscription {
  id: UUID;
  name: string;
  provider: string;
  source_kind: "playlist" | "channel" | string;
  source_id: string;
  source_url: string;
  mode: SubscriptionMode;
  acquisition_mode: SubscriptionAcquisitionMode;
  schedule: SubscriptionSchedule;
  cron: string | null;
  enabled: boolean;
  playlist_id: UUID | null;
  min_duration_s: number | null;
  max_duration_s: number | null;
  max_entries: number | null;
  removal_policy: RemovalPolicy;
  last_sync_at: ISODateTime | null;
  last_success_at: ISODateTime | null;
  last_error: string | null;
  next_sync_at: ISODateTime | null;
  counts: Partial<Record<SubscriptionEntryStatus, number>>;
  created_at: ISODateTime;
}

export interface SubscriptionSettingsBody {
  name?: string;
  mode: SubscriptionMode;
  /** Left out: unchanged on update; on create, the person's monitoring profile's playlist behaviour, else `none`. */
  acquisition_mode?: SubscriptionAcquisitionMode;
  schedule: SubscriptionSchedule;
  cron?: string | null;
  removal_policy: RemovalPolicy;
  min_duration_s?: number | null;
  max_duration_s?: number | null;
  max_entries?: number | null;
}

export interface CreateSubscriptionRequest extends SubscriptionSettingsBody, FolderFields {
  url: string;
  /** Authorize the playlist/channel for downloads in the same step (`acquisition.manage`). */
  authorize_source?: boolean;
}

export type UpdateSubscriptionRequest = Partial<SubscriptionSettingsBody> & { enabled?: boolean };

export type SyncRunState = "queued" | "running" | "completed" | "failed" | "cancelled" | string;

export interface SyncRun {
  id: UUID;
  trigger: string;
  state: SyncRunState;
  added: number;
  removed: number;
  reordered: number;
  matched: number;
  queued: number;
  unavailable: number;
  /** YouTube subscriptions: videos linked to their tracks by this sync. */
  videos_linked?: number;
  /** Phase 37: entries edited at the source, replaced by another track, and available again. */
  metadata_changed?: number;
  replaced?: number;
  newly_available?: number;
  error: string | null;
  created_at: ISODateTime;
  started_at: ISODateTime | null;
  finished_at: ISODateTime | null;
}

export interface SubscriptionEntry {
  id: UUID;
  item_id: string;
  source_url: string | null;
  position: number;
  title: string;
  artists: string[];
  duration_ms: number | null;
  status: SubscriptionEntryStatus;
  track_id: UUID | null;
  score: number | null;
  download_job_id: UUID | null;
  message: string | null;
  /** Spotify sources: album and ISRC from the playlist, and scored YouTube candidates. */
  album?: string | null;
  isrc?: string | null;
  found_url?: string | null;
  found_score?: number | null;
  found_candidates?: FoundCandidate[];
  first_seen_at: ISODateTime;
  removed_at: ISODateTime | null;
}

// ---------------------------------------------------------------------------
// Spotify integration (metadata only)

export interface SpotifyAccount {
  display_name: string | null;
  external_user_id: string | null;
  status: "connected" | "error";
  last_error: string | null;
}

export interface SpotifyStatus {
  configured: boolean;
  redirect_uri: string | null;
  connected: boolean;
  account: SpotifyAccount | null;
  scopes: string[];
}

/**
 * A playlist listed from a music-service account that this person already brought into Sonara: monitored (a
 * subscription), imported (an import whose playlist still exists) or importing (an import that hasn't made its playlist
 * yet). `name` is the Sonara playlist's, or the import's or subscription's while there's no playlist.
 */
export interface InSonara {
  status: "monitored" | "imported" | "importing";
  name: string;
  playlist_id: string | null;
  import_id: string | null;
  subscription_id: string | null;
}

export interface SpotifyPlaylist {
  id: string;
  name: string;
  owner_name: string | null;
  is_owner: boolean;
  collaborative: boolean;
  track_count: number | null;
  image_url: string | null;
  url: string;
  can_monitor: boolean;
  /** Null when not in Sonara yet; older servers leave it out. */
  in_sonara?: InSonara | null;
}

/** Phase 24: a person's TIDAL connection (metadata only). */
export interface TidalAccount {
  display_name: string;
  external_user_id: string;
  status: "connected" | "expired" | (string & {});
  last_error: string | null;
}

export interface TidalStatus {
  /** TIDAL's client ID and secret are set (Settings → Integrations → API keys, or the server's environment). */
  configured: boolean;
  /** The address the TIDAL app must list. */
  redirect_uri: string;
  connected: boolean;
  account: TidalAccount | null;
  scopes: string[];
}

export interface TidalPlaylist {
  id: string;
  name: string;
  description: string;
  track_count: number | null;
  image_url: string | null;
  url: string;
  /** Null when not imported yet; older servers leave it out. */
  in_sonara?: InSonara | null;
}

export interface IntegrationSettings {
  spotify_client_id: string | null;
  spotify_redirect_uri: string | null;
  /** Phase 24: overrides the TIDAL callback address (same rules as Spotify’s). */
  tidal_redirect_uri?: string | null;
}

/** One key of another service (GET /settings/service-keys, system.manage). */
export interface ServiceKeyField {
  /** The setting's name, also what PUT takes (`lastfm_api_key`). */
  name: string;
  label: string;
  /** Write-only: `value` is always null; the page shows "Saved" instead. */
  secret: boolean;
  required: boolean;
  /** The environment variable that also sets it, and wins (`SONARA_LASTFM_API_KEY`). */
  env: string;
  /** Saved on the page, set by the server's environment (read-only here), or not set. */
  source: "settings" | "environment" | null;
  /** The value in use for keys that aren't secret, from either source. */
  value: string | null;
  hint: string | null;
  placeholder: string | null;
  max_length: number;
  /** A saved secret that can't be read any more (Sonara's secret key changed): it must be entered again. */
  error: string | null;
}

export interface ServiceKeyService {
  /** lastfm, acoustid, audd, acrcloud, jamendo, tidal, soundcloud, musicbrainz, oidc. */
  id: string;
  name: string;
  /** What the key enables. */
  description: string;
  /** Where to get a key. */
  url: string | null;
  /** Every required key has a value (a service with none required: any of its keys). */
  configured: boolean;
  fields: ServiceKeyField[];
  /** What's wrong beyond the keys (Last.fm: the key's owner needs Last.fm Pro since 1 December 2026), or null. */
  notice?: string | null;
}

/** API keys of other services, set in Settings → Integrations → API keys instead of the server's environment. */
export interface ServiceKeys {
  services: ServiceKeyService[];
}

// ---------------------------------------------------------------------------
// Phase 6a: genres, eras, metadata editor and history

export interface Genre {
  id: UUID;
  name: string;
  slug: string;
  parent_id: UUID | null;
  is_system: boolean;
  auto_created: boolean;
  needs_review: boolean;
  description: string | null;
  /** Tracks assigned directly to this genre (sub-genres not included). */
  track_count: number;
  /** Normalized spellings, e.g. "hiphoprap". */
  aliases: string[];
}

export interface GenresResponse {
  items: Genre[];
  uncategorized_count: number;
  ignored: string[];
}

export interface Era {
  id: string;
  label: string;
  start_year: number | null;
  end_year: number | null;
  track_count: number;
  album_count: number;
}

export const PRECEDENCE_CATEGORIES = ["authoritative", "embedded", "enrichment", "inferred"] as const;
export type PrecedenceCategory = (typeof PRECEDENCE_CATEGORIES)[number];

export interface MetadataSettings {
  precedence: PrecedenceCategory[];
}

export interface MetadataField<V = unknown> {
  value: V;
  /** user | embedded | filename | … (absent for album/artist fields). */
  source?: string | null;
  locked: boolean;
}

export interface MetadataSourceValues {
  source: string;
  category: string;
  verified: boolean;
  values: Record<string, unknown>;
}

export interface GenreAssignment {
  id: UUID;
  name: string;
  source: string;
  confidence: number;
}

export interface TrackMetadata {
  track: ApiTrack;
  fields: Record<string, MetadataField>;
  sources: MetadataSourceValues[];
  genres: GenreAssignment[];
  /** Phase 6c: every mood/activity assignment (all sources, including decisions). */
  moods?: MoodAssignment[];
  /** Phase 6c: uncertain assignments waiting for review. */
  suggestions?: MoodAssignment[];
  change_set_id: UUID | null;
}

export interface TrackEditBody {
  title?: string;
  artists?: string[];
  featured_artists?: string[];
  album?: string | null;
  album_artist?: string | null;
  track_number?: number | null;
  disc_number?: number | null;
  year?: number | null;
  explicit?: boolean | null;
  isrc?: string | null;
  composer?: string | null;
  genre_ids?: UUID[];
  mood_ids?: UUID[];
  activity_ids?: UUID[];
  languages?: string[];
  lock?: string[];
  unlock?: string[];
}

export interface BulkEditBody extends Omit<TrackEditBody, "title" | "track_number" | "isrc" | "mood_ids" | "activity_ids" | "languages"> {
  track_ids: UUID[];
  add_genre_ids?: UUID[];
  remove_genre_ids?: UUID[];
}

export interface EntityMetadata {
  id: UUID;
  fields: Record<string, MetadataField>;
  change_set_id: UUID | null;
}

export const ALBUM_TYPES = ["album", "single", "ep", "compilation", "live", "soundtrack", "remix", "other"] as const;
export type AlbumType = (typeof ALBUM_TYPES)[number];

export interface AlbumEditBody {
  title?: string;
  album_artist?: string;
  release_year?: number | null;
  release_date?: string | null;
  original_year?: number | null;
  label?: string | null;
  album_type?: AlbumType;
  compilation?: boolean;
  lock?: string[];
  unlock?: string[];
}

export interface ArtistEditBody {
  name?: string;
  sort_name?: string;
  lock?: string[];
  unlock?: string[];
}

export type ChangeAction = "edit" | "bulk_edit" | "merge" | "undo" | (string & {});

export interface ChangeSet {
  id: UUID;
  actor: { id: UUID; username: string } | null;
  source: string;
  action: ChangeAction;
  entity_type: string;
  entity_count: number;
  summary: string;
  undoable: boolean;
  undone_at: ISODateTime | null;
  reverts_id: UUID | null;
  created_at: ISODateTime;
}

export interface ChangeEntry {
  entity_type: string;
  entity_id: UUID;
  field: string;
  old_value: unknown;
  new_value: unknown;
  old_locked: boolean | null;
  new_locked: boolean | null;
  created_at: ISODateTime;
}

export interface ChangeSetDetail extends ChangeSet {
  entries: ChangeEntry[];
}

export interface UndoConflict {
  entity_type: string;
  entity_id: UUID;
  field: string;
  reason: string;
}

export interface UndoResult {
  change_set: ChangeSet;
  conflicts: UndoConflict[];
}

// ---------------------------------------------------------------------------
// Phase 6b/6c: MusicBrainz enrichment, moods/activities/languages, audio analysis, review

export type MoodKind = "mood" | "activity";

export interface Mood {
  id: UUID;
  name: string;
  slug: string;
  kind: MoodKind;
  description: string | null;
  track_count: number;
}

export interface MoodsResponse {
  moods: Mood[];
  activities: Mood[];
}

export interface MoodAssignment {
  id: UUID;
  name: string;
  kind: MoodKind;
  /** embedded | musicbrainz | analysis | rules | user | … */
  source: string;
  confidence: number;
}

export interface LanguageCount {
  code: string;
  track_count: number;
}

export interface TrackLanguageValue {
  code: string;
  /** known | inferred | … */
  status: string;
  source: string;
}

export type EnrichmentStatus = "pending" | "matched" | "review" | "no_match" | "rejected" | "error";
export type EnrichmentMethod = "recording_id" | "isrc" | "search" | "manual";

export interface MbCandidate {
  recording_id: string;
  title: string;
  artist: string;
  length_ms: number | null;
  isrcs: string[];
  release_id: string | null;
  album: string | null;
  date: string | null;
  country: string | null;
  track_number: number | null;
  disc_number: number | null;
  release_type: string | null;
  score: number;
  factors: MatchFactors;
}

export interface Enrichment {
  provider: string;
  status: EnrichmentStatus;
  method: EnrichmentMethod | null;
  score: number | null;
  recording_id: string | null;
  release_id: string | null;
  candidates: MbCandidate[];
  last_error: string | null;
  attempted_at: ISODateTime | null;
  next_attempt_at: ISODateTime | null;
}

export interface EnrichmentOverview {
  musicbrainz_enabled: boolean;
  cover_art_enabled: boolean;
  counts: Partial<Record<EnrichmentStatus, number>>;
  user_agent: string;
  /** Optional Last.fm tags (the key comes from Settings → Integrations → API keys or the server's environment). */
  lastfm_enabled?: boolean;
  lastfm_key_configured?: boolean;
  lastfm_counts?: Partial<Record<EnrichmentStatus, number>>;
}

export interface AnalysisFeatures {
  status: "ok" | "failed";
  error: string | null;
  analyzer_version: number;
  duration_ms: number | null;
  /** How much of it was analyzed: less than `duration_ms` when the song is longer than the server analyzes. Missing before Sonara 1.16. */
  covers_ms?: number | null;
  loudness_lufs: number | null;
  loudness_range_lu: number | null;
  peak_dbfs: number | null;
  bpm: number | null;
  bpm_confidence: number | null;
  key: string | null;
  mode: string | null;
  camelot: string | null;
  key_confidence: number | null;
  energy_estimate: number | null;
  danceability_estimate: number | null;
  leading_silence_ms: number | null;
  trailing_silence_ms: number | null;
  analyzed_at: ISODateTime | null;
  stale: boolean;
  not_included: string[];
}

export interface TrackAnalysis {
  features: AnalysisFeatures | null;
}

export interface AnalysisOverview {
  enabled: boolean;
  ffmpeg_available: boolean;
  /** Phase 6d: Chromaprint's fpcalc, for duplicate detection by sound. */
  fpcalc_available?: boolean;
  fingerprints?: { fingerprinted: number; failed: number; pending: number };
  problem: string | null;
  analyzer_version: number;
  max_minutes: number;
  counts: { analyzed: number; failed: number; pending: number };
  not_included: string[];
}

export interface AnalysisSettings {
  enabled: boolean;
  max_minutes: number;
}

export interface ReviewCounts {
  enrichment: number;
  genres: number;
  moods: number;
  unknown_language: number;
}

export interface ReviewEnrichmentItem {
  track: ApiTrack;
  enrichment: Enrichment;
}

export interface ReviewMoodItem {
  track: ApiTrack;
  suggestions: MoodAssignment[];
}

export interface ReviewPage<T> {
  items: T[];
  total: number;
}

// ---------------------------------------------------------------------------
// Phase 6d: duplicates

/** Phase 11: tier 1 `exact`, 2 `identical`, 3 `same_recording` / `possible`, 4 `related` (other versions, never merged). */
export type DuplicateKind = "exact" | "identical" | "same_recording" | "possible" | "related";
export type DuplicateTier = 1 | 2 | 3 | 4;
export type DuplicateReason = "checksum" | "isrc" | "musicbrainz" | "fingerprint" | "metadata" | "other_version" | "same_song" | "mastering";
/** Phase 33 (§48.8): the finer kind of duplicate or related recording a group is. */
export type DuplicateClass =
  | "identical_files"
  | "re_encode"
  | "quality_variant"
  | "mastering"
  | "modified_performance"
  | "independent_performance"
  | "other_version"
  | "different_recording"
  | "similar_metadata";

export interface DuplicateMember {
  track: ApiTrack;
  reasons: string[];
  similarity: number | null;
  file_count: number;
}

export interface DuplicateGroup {
  id: UUID;
  kind: DuplicateKind | (string & {});
  tier: DuplicateTier;
  /** null for groups found before classes existed. */
  duplicate_class?: DuplicateClass | (string & {}) | null;
  status: "open" | "resolved";
  resolution: "merged" | "kept_both" | null;
  confidence: number;
  suggested_keep_track_id: UUID;
  members: DuplicateMember[];
  /** Why these recordings shouldn't be merged without a look; automatic merges skip such groups. */
  warnings?: string[];
  created_at: ISODateTime;
  resolved_at: ISODateTime | null;
}

/** `GET /library/duplicates`: tiers 1–3 without `tier`; `tiers` counts every tier for the requested status. */
export interface DuplicatesPage extends ReviewPage<DuplicateGroup> {
  tiers: Record<string, number>;
}

export interface ResolveDuplicateBody {
  action: "keep_both" | "merge";
  keep_track_id?: UUID;
  remove_files?: boolean;
}

export interface ResolveDuplicateResult {
  group: DuplicateGroup;
  kept_track_id: UUID | null;
  merged: number;
  /** Files moved to the duplicates backup folder (the key predates it). */
  files_moved_to_trash: number;
  files_left_in_place: number;
  /** Why no file could be moved (the backup folder can't be used), if so. */
  backup_problem?: string | null;
  /** What stood against merging (merged anyway). */
  warnings?: string[];
  /** Confirmed or hand-made links the merge couldn't carry over (a link to itself or a derivation loop). */
  dropped_links?: number;
}

export interface BulkResolveResult {
  resolved: number;
  /** Already resolved, gone, related versions (they can't be merged), or groups with a warning (merged one by one). */
  skipped: number;
  merged: number;
  files_moved_to_trash: number;
  files_left_in_place: number;
  backup_problem: string | null;
}

/** A copy a merge moved out of its library into the backup folder. */
export interface DuplicateBackup {
  id: UUID;
  group_id: UUID | null;
  /** The track the merge kept. */
  track_id: UUID | null;
  library_root_id: UUID | null;
  root_name: string;
  /** Where it was, inside its library. */
  relative_path: string;
  /** Where it is now. */
  backup_path: string;
  title: string;
  artist: string;
  size_bytes: number | null;
  status: "backed_up" | "restored";
  /** Moved by an automatic decision. */
  automatic: boolean;
  created_at: string;
  restored_at: string | null;
  restored_path: string | null;
}

export interface DuplicateBackupsPage {
  items: DuplicateBackup[];
  total: number;
  /** The backup folder merges use now. */
  folder: string;
  folder_problem: string | null;
}

export type DuplicateAction = "ask" | "keep_both" | "keep_best" | "keep_original" | "keep_smallest" | "prefer_lossless" | "quarantine" | "ignore";

/** Settings group `duplicates` (`library.manage`). */
export interface DuplicateSettings {
  action: DuplicateAction;
  /** 0.9–1.0: automatic actions apply only to tier 1–2 groups at least this confident. */
  min_confidence: number;
  show_related: boolean;
  /** Automatic merges move the other copies to the backup folder (and the merge dialog ticks it). */
  move_files: boolean;
  /** Absolute path as the server sees it; null: the quarantine folder's `duplicates`. */
  backup_folder: string | null;
}

// ---------------------------------------------------------------------------
// Phase 11: recognition

export type RecognitionStatus = "queued" | "matched" | "review" | "no_match" | "failed" | "applied" | "rejected";
/** `needs_review` = `matched` + `review`. */
export type RecognitionFilter = RecognitionStatus | "needs_review";
export type RecognitionReason = "untagged" | "generic_title" | "unknown_artist" | "requested";

export interface RecognitionCandidate {
  key: string;
  /** `module:<id>` for recognizers added by modules. */
  provider: "local" | "acoustid" | "audd" | "acrcloud" | (string & {});
  providers: string[];
  /** 0–1. */
  score: number;
  method: "fingerprint" | "checksum" | (string & {});
  recording_id: string | null;
  /** An identified library track that is the same recording. */
  track_id: UUID | null;
  title: string | null;
  artist: string | null;
  album: string | null;
  duration_s: number | null;
  /** The service's page for the song (AudD), when given. */
  link?: string | null;
}

/** Phase 23: a paid recognition service (AudD, ACRCloud). */
export interface RecognitionService {
  id: "audd" | "acrcloud" | (string & {});
  name: string;
  /** Its keys are set on the server. */
  configured: boolean;
  /** Configured and switched on in the `recognition` settings. */
  enabled: boolean;
}

/** Whether what the microphone hears can be identified here (`GET /recognition/listen`). */
export interface RecognitionListening {
  available: boolean;
  /** Why it isn't available (switched off, no service set up, or today's paid limit reached). */
  reason: string | null;
  /** Service names, e.g. ["AudD", "ACRCloud"]. */
  services: string[];
}

export interface ListenMatch extends RecognitionCandidate {
  isrc: string | null;
  release_year: number | null;
  /** The library's copy (by MusicBrainz id, ISRC, or a confident title and artist match). */
  library_track: ApiTrack | null;
}

export interface ListenResult {
  status: "matched" | "no_match";
  matches: ListenMatch[];
  providers: string[];
  error: string | null;
}

export interface RecognitionJob {
  id: UUID;
  status: RecognitionStatus | (string & {});
  reason: RecognitionReason | (string & {});
  best_score: number | null;
  candidates: RecognitionCandidate[];
  providers: string[];
  error: string | null;
  attempts: number;
  next_attempt_at: ISODateTime | null;
  decided_at: ISODateTime | null;
  created_at: ISODateTime;
  updated_at: ISODateTime;
  track: ApiTrack | null;
}

export interface FingerprintCounts {
  total: number;
  identified: number;
  orphaned: number;
}

export interface RecognitionSummary {
  /** The `recognition` settings group switch. */
  enabled: boolean;
  unidentified: number;
  jobs: Partial<Record<RecognitionStatus, number>>;
  needs_review: number;
  potential_duplicates: number;
  fingerprints: FingerprintCounts;
  fpcalc_available: boolean;
  acoustid_configured: boolean;
  /** Phase 23: AudD and ACRCloud. */
  services: RecognitionService[];
  paid_used_today: number;
  paid_daily_limit: number;
  microphone: RecognitionListening;
  /** The last provider error, e.g. a rejected AcoustID key. */
  problem: string | null;
}

/** Settings group `recognition` (`metadata.edit`). */
export interface RecognitionSettings {
  enabled: boolean;
  auto_queue: boolean;
  acoustid: boolean;
  /** Phase 23: paid services, used only when their keys are set. */
  audd: boolean;
  acrcloud: boolean;
  /** 0–100 000 paid requests a day (library and microphone together). */
  paid_daily_limit: number;
  /** Allows identifying what the microphone hears. */
  microphone: boolean;
  auto_apply: boolean;
  /** 0.5–1.0. */
  auto_apply_score: number;
}

// ---------------------------------------------------------------------------
// Phase 7a: smart playlists, custom tags, ratings

export type RuleMatch = "all" | "any";

/** The period a condition goes by (Phase 43): a preset of the catalog's `periods`, or two dates (both included). */
export type RulePeriod = { preset: string } | { from: string; to: string };

export interface RuleCondition {
  field: string;
  op: string;
  value?: unknown;
  value2?: unknown;
  period?: RulePeriod | null;
}

export interface RuleGroup {
  match: RuleMatch;
  rules: (RuleCondition | RuleGroup)[];
}

export type SmartFieldKind = "text" | "artist" | "album" | "genre" | "mood" | "language" | "tag" | "number" | "key" | "date" | "bool" | "format" | (string & {});

export interface SmartField {
  name: string;
  label: string;
  kind: SmartFieldKind;
  ops: string[];
  personal: boolean;
  unit: string | null;
  minimum: number | null;
  maximum: number | null;
  /** Since 1.15.0: a condition on it carries a period, or may (without one: all time). */
  period?: "needed" | "possible" | null;
}

export interface SmartFieldCatalog {
  fields: SmartField[];
  /** Since 1.15.0: the presets a condition's `period` may name. */
  periods?: { value: string; label: string }[];
  sorts: string[];
  formats: string[];
  keys: string[];
  max_tracks: number;
  max_conditions: number;
  max_depth: number;
}

export type SmartSortDirection = "asc" | "desc";

export interface SmartConfig {
  rules: RuleGroup;
  sort?: string;
  sort_direction?: SmartSortDirection;
  limit_tracks?: number | null;
  limit_minutes?: number | null;
}

export interface SmartTemplate {
  name: string;
  description: string;
  rules: RuleGroup;
  sort: string;
  sort_direction: SmartSortDirection;
  limit_tracks?: number | null;
}

export interface SmartPreview {
  matched: number;
  track_count: number;
  duration_ms: number;
  tracks: ApiTrack[];
}

export interface SmartPlaylist {
  playlist: Playlist;
  rules: RuleGroup;
  sort: string;
  sort_direction: SmartSortDirection;
  limit_tracks: number | null;
  limit_minutes: number | null;
  matched: number;
  refreshed_at: ISODateTime | null;
  error: string | null;
  uses_listening_data: boolean;
  /** Since 1.15.0: it has no rules, Sonara Insights fills it once a day. What it asks is told to its owner only. */
  insights?: { summary: string | null; question: Record<string, unknown> | null } | null;
}

export interface CreateSmartPlaylistBody extends SmartConfig {
  name: string;
  description?: string;
  folder_id?: UUID | null;
  visibility?: PlaylistVisibility;
}

export interface Tag {
  id: UUID;
  name: string;
  slug: string;
  track_count: number;
}

// ---------------------------------------------------------------------------
// Phase 7b/7c: recommendations, mixes, radio, phrase search

export interface MixSummary {
  id: string;
  kind: string;
  title: string;
  subtitle: string | null;
  track_count: number;
  artwork_urls: string[];
}

export interface HomeSection {
  id: string;
  title: string;
  subtitle: string | null;
  mixes: MixSummary[];
  tracks: ApiTrack[];
}

export interface HomeRecommendations {
  cold_start: boolean;
  sections: HomeSection[];
}

export interface Mix {
  id: string;
  kind: string;
  title: string;
  subtitle: string | null;
  tracks: ApiTrack[];
}

export interface RelatedArtist {
  id: UUID;
  name: string;
  artwork_url: string | null;
  score: number;
  reasons: string[];
}

export type HiddenEntityType = "track" | "artist";

export interface HiddenItem {
  entity_type: HiddenEntityType;
  entity_id: UUID;
  name: string;
}

export interface SearchChip {
  label: string;
  /** The words of the query this chip came from. */
  words: string;
  condition: RuleCondition;
}

export interface SearchInterpretation {
  chips: SearchChip[];
  text: string;
  matched: number;
  tracks: ApiTrack[];
}

export interface SearchExtras {
  query: string;
  interpretation: SearchInterpretation | null;
  playlists: { id: UUID; name: string; kind: string; track_count: number }[];
  genres: { id: UUID; name: string }[];
  moods: { id: UUID; name: string; kind: MoodKind }[];
  tags: { id: UUID; name: string }[];
  /** Phase 42 (absent on older servers): Blends you're in, by name; `kind` is always "blend". */
  blends?: { id: UUID; name: string; kind: string }[];
  /** Phase 43 (absent on older servers): your Insights dashboards and reports by name; a report's `kind` is its scope. */
  insights_dashboards?: { id: UUID; name: string }[];
  insights_reports?: { id: UUID; name: string; kind: string }[];
  /** Phase 44 (absent on older servers): Visualizer presets you can use; `ref` names one everywhere ("builtin:aurora"). */
  visualizer_presets?: { ref: string; name: string; category: string; preview_url: string | null }[];
}

export interface SearchSuggestion {
  type: "artist" | "album" | "track" | "genre" | "mood" | (string & {});
  id: UUID;
  label: string;
}

export type DiscoveryDiversity = "low" | "balanced" | "high";

export interface DiscoveryPreferences {
  diversity?: DiscoveryDiversity;
  on_repeat_days?: number;
}

// ---------------------------------------------------------------------------
// Phase 8: streaming quality and lyrics

export interface StreamInfo {
  url: string;
  transcoded: boolean;
  quality: string;
  codec: string;
  bitrate_kbps: number | null;
  lossless: boolean;
  sample_rate_hz: number | null;
  reason: string;
  /** Phase 31: how the stream is delivered (absent on older servers). "direct" answers with a redirect to a short-lived storage URL; "gateway" (Phase 34) with a redirect to the location's cloud gateway. */
  delivery?: StreamDelivery;
  availability?: Availability;
  /** Where the copy that streams is stored; only for `storage.manage`. */
  location?: { id: UUID; name: string; tier: string } | null;
  /** Phase 34, only while the server enforces playback limits: whether the player may preload the next track. */
  prefetch_allowed?: boolean;
  /** A lower quality an allowance that's running low asks for. */
  quality_hint?: "high" | "standard" | "data_saver";
  /** How the tightest allowance counts this stream: exactly (strict) or from estimates (direct links). */
  enforcement?: "strict" | "estimated";
  /** Bytes left of the tightest allowance. */
  remaining_bytes?: number;
  /** Phase 34: the key of what a stream request sends (`<audio file id>.<content version>.<encoding>`); stream
   *  responses carry it as their strong ETag and in `X-Sonara-Media-Key`. */
  media_key?: string;
  /** Phase 34: a stored streaming variant's profile key when one is sent instead of a transcode. */
  variant?: string | null;
  /** Phase 34: where the server thinks the client is (only on servers with remote storage). */
  network?: "local" | "remote";
  /** Phase 36: the asset whose bytes are sent (another asset of the recording on a fallback). Absent on older servers. */
  audio_file_id?: UUID;
  /** Phase 36: the bit depth of a lossless delivery; null for a lossy one (absent on older servers). */
  bit_depth?: number | null;
  /** Phase 36: the lossless source is verified lossless (decoded, intact, no lossy-origin indicators). */
  verified_lossless?: boolean;
  /** Phase 36: the analysed authenticity of a lossless delivery's source (absent when not analysed). */
  authenticity?: StreamAuthenticity;
  /** Phase 36: another asset (or the previous asset's stored variant) is sent instead of the preferred one. */
  fallback?: boolean;
  /** Why: every copy of the preferred asset is unreachable, or a promoted asset's variants are still being made. */
  fallback_reason?: "preferred_unreachable" | "previous_variant";
  /** Phase 36: the listener's playback mode (Settings → Playback). */
  mode?: PlaybackQualityMode;
}

export type StreamAuthenticity = "no_indicators" | "possible_lossy_origin" | "likely_lossy_origin" | "confirmed_by_source" | "not_assessable";

/** Phase 36: how the server picks a stream's quality (`preferences.playback.quality_mode`); "custom" uses the listener's own qualities. */
export type PlaybackQualityMode = "original" | "highest_compatible" | "balanced" | "data_saver" | "automatic" | "custom";

export type StreamDelivery = "local" | "cached" | "proxied" | "direct" | "gateway";

export interface LyricsWord {
  time_ms: number;
  /** Null when nothing marks the end (a line's last word without a closing time). */
  end_ms: number | null;
  /** Includes the space that follows it: a line's words join into its text. */
  text: string;
}

export interface LyricsLine {
  time_ms: number;
  text: string;
  /** Empty when the line is timed as a whole. */
  words: LyricsWord[];
}

export type LyricsStatus = "unknown" | "found" | "none" | "instrumental" | "error";
export type LyricsLookup = "available" | "later" | "not_needed" | "disabled";

export interface Lyrics {
  track_id: UUID;
  status: LyricsStatus;
  /** `lrclib_original`: a speed edit's original lyrics from LRCLIB, retimed to the edit; `retimed`: the original's own
   * stored lyrics (it's in the library), retimed; `lrcred`: from lrc.red (Phase 33). */
  source: "user" | "embedded" | "sidecar" | "lrclib" | "lrclib_original" | "retimed" | "lrcred" | null;
  /** Phase 33: lrc.red lyrics — the song's page there (credited and linked wherever they're shown). */
  source_url?: string | null;
  synced: boolean;
  /** At least one line has word timings. */
  word_synced: boolean;
  lines: LyricsLine[];
  plain: string | null;
  lrc: string | null;
  language: string | null;
  offset_ms: number;
  locked: boolean;
  fetched_at: ISODateTime | null;
  next_retry_at: ISODateTime | null;
  error: string | null;
  lookup: LyricsLookup;
  /** Sharing with LRCLIB for the person asking (Phase 28c). */
  share: "available" | "unavailable" | "not_allowed" | "disabled";
  /** Why the lyrics can't be shared, when `share` is "unavailable". */
  share_reason: string | null;
  /** The lyrics came from LRCLIB and can be reported there as wrong. */
  can_report: boolean;
}

/** Phase 32a: lyrics a track could use (`GET /tracks/{id}/lyrics/candidates`); listing saves nothing. */
export interface LyricsCandidate {
  /** `current` | `embedded` | `sidecar` | `lrclib:<id>` | `lrcred:<isrc>` | `retimed:library` | `retimed:lrclib:<id>`. */
  id: string;
  /** Where the lyrics come from; for `current`, the stored source. */
  source: "lrclib" | "embedded" | "sidecar" | "user" | "lrclib_original" | "retimed" | "lrcred";
  current: boolean;
  provider_id: string | null;
  /** As LRCLIB has them (null for the file's own lyrics). */
  title: string | null;
  artist: string | null;
  album: string | null;
  duration_ms: number | null;
  /** Within 3 s of the track's length (null when either is unknown). */
  duration_match: boolean | null;
  /** LRCLIB's exact match for the track's title, artist, album and length. */
  signature: boolean;
  kind: "word_synced" | "synced" | "plain" | "instrumental";
  synced: boolean;
  word_synced: boolean;
  instrumental: boolean;
  lines: LyricsLine[];
  plain: string | null;
  lrc: string | null;
  /** The stored timing correction (current only). */
  offset_ms: number;
  /** Current only: a hand edit or an earlier choice. */
  locked: boolean;
  /** Phase 33, retimed: how much faster (above 1) or slower the edit plays than its original. */
  ratio?: number | null;
  /** Phase 33, retimed: from both recordings' measured tempo (`bpm`) or their lengths (`duration`). */
  ratio_basis?: "bpm" | "duration" | null;
  /** Phase 33, retimed from the original in the library. */
  original_track_id?: UUID | null;
  /** Phase 33, lrc.red: the song's page there. */
  link?: string | null;
}

export interface LyricsCandidates {
  track_id: UUID;
  /** The track's length. */
  duration_ms: number | null;
  items: LyricsCandidate[];
  lrclib: "ok" | "disabled" | "not_searched" | "unavailable" | "error";
  lrclib_error: string | null;
  /** Phase 33: the same states for lrc.red. */
  lrcred?: "ok" | "disabled" | "not_searched" | "unavailable" | "error";
  lrcred_error?: string | null;
}

/** `POST /tracks/{id}/lyrics/choose`: without text the candidate is kept as it is. */
export interface LyricsChoice {
  candidate: string;
  lrc?: string | null;
  plain?: string | null;
  instrumental?: boolean;
  offset_ms: number;
  language?: string | null;
}

export interface LyricsContribution {
  id: UUID;
  kind: "publish" | "report";
  status: "queued" | "working" | "sent" | "failed";
  title: string;
  artist: string;
  word_synced: boolean;
  message: string | null;
  created_at: ISODateTime;
  finished_at: ISODateTime | null;
}

/** Phase 33: where lyrics come from, ranked by `provider_order`. */
export type LyricsProvider = "embedded" | "sidecar" | "lrclib" | "lrcred" | "retimed";

export interface LyricsSettings {
  lrclib_enabled: boolean;
  prefetch: boolean;
  write_sidecar: boolean;
  /** People with lyrics.share may publish lyrics to LRCLIB and report wrong ones. */
  sharing: boolean;
  /** Phase 33: synced lyrics beat plain text; among them the earlier source wins. */
  provider_order?: LyricsProvider[];
  /** Phase 33: a speed edit's original lyrics, retimed: kept automatically, or only offered in the chooser. */
  retimed_lyrics?: "apply" | "suggest";
  /** Phase 33: also ask lrc.red (off by default; needs a contact email address). */
  lrcred_enabled?: boolean;
  lrcred_contact?: string | null;
}

// ---------------------------------------------------------------------------
// Devices and Sonara Connect (Phase 8)

export type DeviceType = "browser" | "desktop" | "mobile" | "tablet" | "tv" | "speaker" | "other";

export interface Device {
  id: UUID;
  name: string;
  device_type: DeviceType;
  client_name: string | null;
  client_version: string | null;
  /** Streams requested with this device's id use it unless the request names a quality. */
  quality_override: ServerStreamingQuality | null;
  /** Phase 34: the device's quality on remote connections (null: quality_override, else the account's). */
  remote_quality_override?: ServerStreamingQuality | null;
  last_active_at: ISODateTime | null;
  created_at: ISODateTime;
  online: boolean;
  active: boolean;
  /** Phase 43: the person's own name for devices that belong together. */
  group_name?: string | null;
  /** Phase 43: past the 50 listed ones; back in the list as soon as it connects again. */
  hidden?: boolean;
}

export interface DeviceCreateRequest {
  name: string;
  device_type?: DeviceType;
  client_name?: string;
  client_version?: string;
  capabilities?: Record<string, unknown>;
}

export interface DeviceUpdateRequest {
  name?: string;
  group_name?: string | null;
  quality_override?: ServerStreamingQuality | null;
  remote_quality_override?: ServerStreamingQuality | null;
}

/** What a device reports it is playing (`state` messages); the server adds `device_id` and `updated_at`. */
export interface ConnectState {
  track_id: UUID | null;
  position_ms?: number;
  duration_ms?: number;
  playing?: boolean;
  volume?: number;
  shuffle?: boolean;
  repeat?: RepeatModeApi;
  queue_version?: number;
  device_id?: UUID;
  updated_at?: ISODateTime;
  /** Phase 43: the play being reported and what started the track, for the device that takes over. */
  play_id?: string;
  source_kind?: string;
  source_ref?: string;
}

export interface ConnectStatus {
  devices: Device[];
  active_device_id: UUID | null;
  state: ConnectState | null;
}

// ---------------------------------------------------------------------------
// Playlist sharing, activity and notifications (Phase 9)

export type MemberRole = "viewer" | "collaborator";

export interface PlaylistMember {
  user: PlaylistPerson;
  role: MemberRole;
  can_remove: boolean;
  can_reorder: boolean;
  added_at: ISODateTime;
}

export interface PlaylistMembers {
  owner: PlaylistPerson;
  visibility: PlaylistVisibility;
  members: PlaylistMember[];
}

export interface MemberRequest {
  role: MemberRole;
  can_remove?: boolean;
  can_reorder?: boolean;
}

export type PlaylistActivityAction =
  | "created"
  | "duplicated"
  | "renamed"
  | "description_changed"
  | "visibility_changed"
  | "tracks_added"
  | "tracks_removed"
  | "reordered"
  | "member_added"
  | "member_updated"
  | "member_removed"
  | "member_left";

export interface PlaylistActivity {
  id: UUID;
  /** One of PlaylistActivityAction; unknown actions from newer servers are possible. */
  action: string;
  actor: PlaylistPerson | null;
  details: Record<string, unknown>;
  created_at: ISODateTime;
  updated_at: ISODateTime;
}

export type NotificationCategory =
  | "playlists"
  | "imports"
  | "subscriptions"
  | "downloads"
  | "library"
  | "system"
  | "account"
  | "rewind"
  | "flow"
  | "collections"
  | "quality"
  | "watch"
  | "migration"
  | "vault"
  | "timemachine"
  | "blend"
  | "scrobbling"
  | "insights";

export interface AppNotification {
  id: UUID;
  category: NotificationCategory | string;
  title: string;
  body: string;
  data: Record<string, unknown>;
  count: number;
  read: boolean;
  created_at: ISODateTime;
  updated_at: ISODateTime;
}

export interface NotificationsPage {
  items: AppNotification[];
  next_cursor: string | null;
  unread_count: number;
}

/** GET /me/activity: what runs in the background, for the activity button in the top bar. */
export type ActivityKey = "downloads" | "scans" | "imports" | "subscriptions" | "inbox" | "compilations" | "automations" | "backups" | "storage";

export interface ActivitySection {
  key: ActivityKey;
  /** Being worked on now. */
  running: number;
  /** Waiting for their turn. */
  queued: number;
  /** Held: downloads awaiting approval or paused, automations waiting or awaiting approval. */
  waiting: number;
  /** Decisions this person can make: downloads to approve, automation approvals. */
  attention: number;
  /** Ended in the last 24 hours. */
  failed_recent: number;
  finished_recent: number;
  /** What runs now: a download's title, the library being scanned (null: every library), an import's name… */
  current: string | null;
  current_detail: string | null;
  /** 0–1, when the running item reports it. */
  progress: number | null;
  /** Files a running scan has checked. */
  items_done: number | null;
  /** The download queue is paused. */
  paused: boolean;
  last_finished_at: ISODateTime | null;
}

export interface ActivitySummary {
  /** Running and queued, across the sections. */
  active: number;
  attention: number;
  sections: ActivitySection[];
}

export interface NotificationCategorySetting {
  key: string;
  label: string;
  description: string;
  muted: boolean;
  mutable: boolean;
}

export interface NotificationSettings {
  categories: NotificationCategorySetting[];
}

// ---------------------------------------------------------------------------
// Listening statistics (Phase 9b)

export type StatsRange = "7d" | "30d" | "90d" | "365d" | "all";

/** A period: a range, or a calendar year or month, in the listener's time zone. */
export interface StatsPeriodQuery {
  range?: StatsRange;
  year?: number;
  month?: number;
  tz: string;
}

export interface StatsPeriod {
  key: string;
  start: ISODateTime | null;
  end: ISODateTime;
  first_day: string;
  last_day: string;
  days: number;
  tz: string;
}

export interface Streak {
  days: number;
  start: string | null;
  end: string | null;
}

export interface StatsOverview {
  period: StatsPeriod;
  listening_ms: number;
  plays: number;
  completed: number;
  skips: number;
  /** Different recordings played; `unmatched_tracks` (Phase 43) of them aren't in the library. */
  tracks: number;
  unmatched_tracks?: number;
  artists: number;
  albums: number;
  active_days: number;
  daily_average_ms: number;
  current_streak: Streak;
  longest_streak: Streak;
  top_hour: number | null;
  genre_count: number;
  genre_diversity: number | null;
  new_artists: number;
  first_played_at: ISODateTime | null;
  history_enabled: boolean;
  /** Phase 38: what the numbers are made of (native and imported plays, what's missing). */
  coverage?: StatsCoverage;
}

/** Phase 38: imported play counts (totals without dates): in tracks' play counts, never in a period's numbers. */
export interface StatsImportedAggregates {
  plays: number;
  tracks: number;
  sources: number;
  /** False when the imported-history preference leaves them out here. */
  counted: boolean;
}

/** Phase 38: what a period's statistics or Rewind are made of. */
export interface StatsCoverage {
  native_events: number;
  imported_events: number;
  /** Imported plays the preference leaves out (excluded sources). */
  excluded_events: number;
  /** Plays imported without a played duration: they count as plays, with no listening time. */
  unknown_duration_events: number;
  unknown_duration_plays: number;
  /** Plays known only to the day (left out of the hours of the day). */
  day_precision_events: number;
  /** Imported plays of recordings not in the library (in totals, not in top lists). */
  unmatched_events: number;
  /** Listening time with the tracks' lengths for plays without a duration (an estimate, labelled as one). */
  estimated_listening_ms: number | null;
  imported_aggregates: StatsImportedAggregates | null;
  history_starts_at: ISODateTime | null;
  imported_included: boolean;
  incomplete: boolean;
  notes: ("starts_mid_period" | "unknown_durations" | "undated_plays" | "day_precision" | "imported_excluded" | string)[];
}

export interface StatsArtistCard {
  id: UUID;
  name: string;
  artwork_url: string | null;
}

export interface StatsAlbumCard {
  id: UUID;
  title: string;
  artist: string;
  year: number | null;
  artwork_url: string | null;
}

export interface TrackStat {
  track: ApiTrack;
  plays: number;
  listening_ms: number;
  skips: number;
  last_played_at: ISODateTime | null;
}

export interface ArtistStat {
  artist: StatsArtistCard;
  plays: number;
  listening_ms: number;
  tracks: number;
}

export interface AlbumStat {
  album: StatsAlbumCard;
  plays: number;
  listening_ms: number;
}

export interface GenreStat {
  genre: { id: UUID; name: string; slug: string };
  plays: number;
  listening_ms: number;
  share: number;
}

export interface GenreStats {
  period: StatsPeriod;
  items: GenreStat[];
  genre_count: number;
  diversity: number | null;
}

export type HistoryBucket = "hour" | "weekday" | "day" | "month" | "year";

export interface BucketStat {
  key: string;
  plays: number;
  listening_ms: number;
}

export interface StatsHistory {
  period: StatsPeriod;
  bucket: HistoryBucket;
  items: BucketStat[];
}

export interface Discovery {
  artist: StatsArtistCard;
  first_played_at: ISODateTime;
  plays: number;
}

// ---------------------------------------------------------------------------
// Webhooks, two-factor sign-in, single sign-on (Phase 9c/9d) and administration (9e)

export interface NotificationServerSettings {
  webhooks_enabled: boolean;
  allow_private_networks: boolean;
}

export interface OidcSettings {
  enabled: boolean;
  provider_name: string;
  issuer: string | null;
  client_id: string | null;
  scopes: string;
  username_claim: string;
  auto_register: boolean;
  default_role: string;
  link_by_email: boolean;
  groups_claim: string;
  allowed_groups: string[];
}

export type WebhookKind = "discord" | "generic";

export interface Webhook {
  id: UUID;
  name: string;
  kind: WebhookKind;
  url_hint: string;
  categories: string[];
  enabled: boolean;
  signed: boolean;
  last_status: "ok" | "retrying" | "failed" | null;
  last_error: string | null;
  last_sent_at: ISODateTime | null;
  failures: number;
  created_at: ISODateTime;
}

export interface WebhookCreateRequest {
  name: string;
  kind: WebhookKind;
  url: string;
  categories: string[];
}

export interface WebhookTestResult {
  ok: boolean;
  status_code: number | null;
  error: string | null;
  webhook: Webhook;
}

export interface TwoFactorStatus {
  enabled: boolean;
  enabled_at: ISODateTime | null;
  recovery_codes_left: number;
  available: boolean;
}

export interface TwoFactorSetup {
  secret: string;
  otpauth_url: string;
  qr_svg: string;
}

export interface OidcStatus {
  enabled: boolean;
  provider_name: string;
}

export interface LinkedIdentity {
  id: UUID;
  provider: string;
  issuer: string;
  email: string | null;
  created_at: ISODateTime;
  last_login_at: ISODateTime | null;
}

export interface AdminOverview {
  version: string;
  generated_at: ISODateTime;
  library: { tracks: number; missing_tracks: number; albums: number; artists: number; playlists: number; audio_files: number; audio_bytes: number };
  people: { users: number; active_users: number; signed_in_last_24h: number; with_sessions: number };
  playback: { devices_online: number; users_online: number; playing_now: number };
  jobs: {
    downloads: { queued: number; running: number; awaiting_approval: number; failed_last_7_days: number };
    imports_active: number;
    recent_imports: { id: UUID; name: string; state: string; total: number; matched: number; finished_at: ISODateTime | null }[];
    last_scan: { state: string; kind: string; created_at: ISODateTime; finished_at: ISODateTime | null; files_added: number; files_missing: number; errors: number } | null;
    failing_tasks: { task: string; error: string | null; last_run_at: ISODateTime | null }[];
    failing_subscriptions: number;
  };
}

// ---------------------------------------------------------------------------
// Backups, maintenance and updates (Phase 10)

export interface BackupSettings {
  enabled: boolean;
  interval: "daily" | "weekly";
  keep: number;
  include_secret_key: boolean;
  include_artwork: boolean;
  /** When a storage routing rule sends backups to a storage location, also keep the file in the backup folder. */
  keep_local_copy: boolean;
}

export interface MaintenanceSettings {
  maintenance_mode: boolean;
  message: string;
  check_for_updates: boolean;
}

export interface Backup {
  id: UUID;
  kind: "manual" | "scheduled";
  status: "queued" | "running" | "completed" | "failed";
  filename: string | null;
  size_bytes: number | null;
  details: { tables?: number; rows?: number; includes?: string[]; alembic_revision?: string } | null;
  error: string | null;
  created_at: ISODateTime;
  started_at: ISODateTime | null;
  finished_at: ISODateTime | null;
  file_present: boolean;
}

export interface UpdateStatus {
  current: string;
  latest: string | null;
  url: string | null;
  available: boolean;
  checked_at: ISODateTime | null;
  error: string | null;
  enabled: boolean;
}

// ---------------------------------------------------------------------------
// Phase 12: Sonara Inbox (`library.manage`)

export type InboxMode = "continuous" | "every_5_minutes" | "hourly" | "daily" | "manual";
export type InboxOperation = "move" | "copy" | "hardlink" | "reflink";
export type InboxReason = "unknown_recording" | "corrupt" | "unsupported" | "uncertain_metadata" | "duplicate" | "conflict" | "permissions" | "no_library";
export type InboxItemStatus = "planned" | "importing" | "imported" | "quarantined" | "skipped" | "failed" | "restored" | "deleted" | "rolled_back";
export type InboxRunStatus = "queued" | "running" | "completed" | "failed" | "rolled_back";

export interface InboxPending {
  ready: number;
  waiting: number;
  other_files: number;
  bytes: number;
}

/** How a folder is watched: filesystem events, the minute check (network filesystems, or chosen), not at all. */
export interface InboxWatch {
  state: "off" | "events" | "polling" | "inactive" | (string & {});
  detail: string | null;
}

/** The main inbox (`id` null, `main` true) or a watched folder, as the status endpoint reports it. */
export interface InboxFolderStatus {
  id: UUID | null;
  name: string;
  path: string;
  main: boolean;
  enabled: boolean;
  mode: InboxMode;
  operation: InboxOperation;
  default_root_id: string | null;
  exists: boolean;
  writable: boolean;
  pending: InboxPending;
  /** This folder is skipped while any are listed. */
  problems: string[];
  watch: InboxWatch;
}

export interface InboxStatus {
  enabled: boolean;
  mode: InboxMode;
  path: string;
  exists: boolean;
  writable: boolean;
  quarantine_path: string;
  /** Totals over every folder. */
  pending: InboxPending;
  quarantined: number;
  /** Every folder's problems; a folder with problems is skipped. */
  problems: string[];
  /** At least one folder can be processed. */
  runnable: boolean;
  /** Files of the latest run waiting in the inbox because no library could receive them. */
  waiting_for_library: number;
  folders: InboxFolderStatus[];
  watch: InboxWatch;
  last_run_id: UUID | null;
  last_run_at: ISODateTime | null;
}

/** An extra watched folder (`/inbox/folders`). */
export interface InboxFolder {
  id: UUID;
  name: string;
  path: string;
  enabled: boolean;
  mode: InboxMode;
  operation: InboxOperation;
  /** null: the inbox's default library. */
  default_root_id: UUID | null;
  created_at: ISODateTime;
  updated_at: ISODateTime;
}

export interface InboxFolderBody {
  name?: string;
  path?: string;
  enabled?: boolean;
  mode?: InboxMode;
  operation?: InboxOperation;
  default_root_id?: string | null;
  create?: boolean;
}

/** Disk space a run needs at one destination (a library, the music videos folder or quarantine). */
export interface InboxUsageDestination {
  key: string;
  kind: "library" | "videos" | "quarantine" | (string & {});
  root_id: string | null;
  name: string;
  files: number;
  bytes: number;
  additional_bytes: number;
  /** Needed only if the filesystem can't make reflinks. */
  maybe_bytes: number;
  free_bytes: number | null;
  /** null: unknown, or files from several filesystems. */
  same_device: boolean | null;
  fits: "yes" | "maybe" | "no" | "unknown" | (string & {});
  /** What every destination on this filesystem needs together. */
  filesystem_needed_bytes?: number;
}

export interface InboxUsage {
  planned_bytes?: number;
  additional_bytes?: number;
  maybe_bytes?: number;
  free_bytes?: Record<string, number | null>;
  destinations?: InboxUsageDestination[];
}

export interface InboxRun {
  id: UUID;
  trigger: "schedule" | "manual" | "preview" | (string & {});
  dry_run: boolean;
  status: InboxRunStatus | (string & {});
  /** all folders, the main inbox, or one watched folder (`folder_id`). */
  scope: "all" | "main" | "folder" | (string & {});
  folder_id: UUID | null;
  counts: Partial<Record<"imported" | "quarantined" | "skipped" | "failed" | "planned" | "waiting" | "other_files" | "deferred", number>>;
  usage: InboxUsage;
  error: string | null;
  started_at: ISODateTime | null;
  finished_at: ISODateTime | null;
  created_at: ISODateTime;
}

export interface InboxCandidate {
  key?: string;
  title?: string | null;
  artist?: string | null;
  album?: string | null;
  score?: number;
  recording_id?: string | null;
  track_id?: string | null;
  provider?: string;
  provider_name?: string | null;
}

export interface InboxItemDetails {
  tags?: Record<string, unknown>;
  source?: "tags" | "recognition" | "review" | "person" | (string & {});
  changes?: Record<string, [unknown, unknown]>;
  candidates?: InboxCandidate[];
  recognized?: unknown;
  musicbrainz?: { method?: string | null; recording_id?: string; release_id?: string | null; filled?: string[]; error?: string };
  album_group?: { files: number; album_artist: string | null; various: boolean; compilation: boolean; discs: number | null; year: number | null; genre: string | null };
  skipped_destinations?: { rule: string | null; root_id: string; problem: string }[];
  same_device?: boolean | null;
  quarantine_operation?: string;
  duplicate_tier?: number | null;
  /** Phase 33: it sounds like this library track but is another version of it (imported, not a duplicate). */
  related_to?: { track_id: UUID; versions: string[]; library_versions: string[] } | null;
  template?: string | null;
  rule?: string | null;
  codec?: string | null;
  bitrate?: number | null;
  lossless?: boolean | null;
  [key: string]: unknown;
}

export interface InboxItem {
  id: UUID;
  run_id: UUID;
  /** null: the main inbox. */
  folder_id: UUID | null;
  source_path: string;
  batch: string;
  kind: "audio" | "video" | "other" | (string & {});
  size_bytes: number;
  status: InboxItemStatus | (string & {});
  reason: InboxReason | (string & {}) | null;
  operation: InboxOperation | (string & {}) | null;
  destination_root_id: UUID | null;
  destination_path: string | null;
  quarantine_path: string | null;
  details: InboxItemDetails;
  score: number | null;
  duplicate_of_track_id: UUID | null;
  track_id: UUID | null;
  video_file_id: UUID | null;
  error: string | null;
  created_at: ISODateTime;
  updated_at: ISODateTime;
}

export type InboxRuleField = "codec" | "lossless" | "genre" | "language" | "album_type" | "artist" | "album_artist" | "compilation" | "soundtrack" | "version_type";

export interface InboxRule {
  name: string;
  /** 0–1000, lowest first. */
  priority: number;
  field: InboxRuleField;
  operator: "equals" | "contains" | "in";
  value: string;
  root_id: string;
}

export type InboxTemplateKind = "default" | "single" | "album" | "compilation" | "various_artists" | "soundtrack" | "multi_disc" | "unidentified" | "music_video";

export interface InboxTemplates {
  default: string;
  single: string | null;
  album: string | null;
  compilation: string | null;
  various_artists: string | null;
  soundtrack: string | null;
  multi_disc: string | null;
  unidentified: string | null;
  /** Music videos, inside the music videos folder (required). */
  music_video: string;
}

/** Settings group `inbox` (`library.manage`); off by default. */
export interface InboxSettings {
  enabled: boolean;
  mode: InboxMode;
  /** auto: filesystem events where they work; polling: always the minute check. */
  watch_method: "auto" | "polling";
  readiness: "stable" | "marker";
  stable_seconds: number;
  marker_name: string;
  operation: InboxOperation;
  default_root_id: string | null;
  rules: InboxRule[];
  templates: InboxTemplates;
  identify: boolean;
  unidentified: "quarantine" | "import";
  duplicates: "quarantine" | "skip" | "import";
  unsupported: "leave" | "quarantine";
  /** Ask MusicBrainz (by recording id or ISRC) before routing, when enrichment uses it. */
  lookup_metadata: boolean;
  quarantine_operation: "move" | "copy";
  remove_empty_folders: boolean;
}

export interface InboxRetryBody {
  title?: string;
  artist?: string;
  album?: string;
  root_id?: string;
  allow_duplicate?: boolean;
  allow_unidentified?: boolean;
}

export interface InboxReviewBody {
  /** A candidate's `key` from `details.candidates`. */
  candidate: string;
  root_id?: string;
  allow_duplicate?: boolean;
}

/** Which folders a run or preview covers: all, the main inbox, or a watched folder's id. */
export type InboxRunTarget = "all" | "main" | (string & {});

// ---------------------------------------------------------------------------
// Phase 13: Sonara Rewind (`library.stream`); replaces Wrapped

export type RewindKind = "week" | "month" | "quarter" | "year" | "lifetime" | "custom";

export interface RewindTrackSnap {
  id: string;
  title: string;
  artists: string[];
  album: string | null;
  album_id: string | null;
  artwork_id: string | null;
  year: number | null;
}

export interface RewindArtistSnap {
  id: string;
  name: string;
  artwork_id: string | null;
}

export interface RewindAlbumSnap {
  id: string;
  title: string;
  artist: string | null;
  artwork_id: string | null;
  year: number | null;
}

export type RewindCard =
  /** Phase 38: `unknown_duration_plays` imported without a duration add no minutes; `estimated_minutes` counts their tracks' lengths. */
  | { type: "listening_time"; minutes: number; hours: number; previous_minutes: number | null; unknown_duration_plays?: number; estimated_minutes?: number | null }
  | { type: "variety"; tracks: number; artists: number; albums: number }
  | { type: "albums_discovered"; count: number }
  | { type: "top_track"; track: RewindTrackSnap | null; plays: number; runners_up: { track: RewindTrackSnap | null; plays: number }[] }
  | { type: "top_artist"; artist: RewindArtistSnap; plays: number; runners_up: { artist: RewindArtistSnap; plays: number }[] }
  | { type: "top_album"; album: RewindAlbumSnap; plays: number; runners_up: { album: RewindAlbumSnap; plays: number }[] }
  | { type: "top_genre"; genre: string; share: number; others: { genre: string; share: number }[] }
  | { type: "top_decade"; decade: string; share: number }
  | { type: "longest_streak"; days: number; start: string; end: string }
  | { type: "busiest_day"; date: string; minutes: number; plays: number }
  | { type: "top_hour"; hour: number }
  /** `date`: the local day; `timed` false: only the day is known (an import). Reports made before 1.15 have neither. */
  | { type: "first_track" | "last_track"; track: RewindTrackSnap | null; played_at: string; date?: string; timed?: boolean }
  | { type: "repeat_day"; track: RewindTrackSnap | null; date: string; plays: number }
  | { type: "rising_artist"; artist: RewindArtistSnap; plays: number; previous_plays: number }
  | { type: "new_favorites"; artists: { artist: RewindArtistSnap; plays: number }[] }
  | { type: "genre_shift"; gained?: { genre: string; from: number; to: number }; lost?: { genre: string; from: number; to: number } }
  | {
      type: "top_composition";
      title: string;
      original_artist: string | null;
      plays: number;
      versions: number;
      recordings: { track: RewindTrackSnap | null; plays: number; types: string[] }[];
    }
  /** `basis`: the share is of listening time (`listening_time`), or of plays in reports made before Phase 33. */
  | { type: "version_mix"; alternative_share: number; basis?: "listening_time" | "plays"; favorite_type: { slug: string; name: string; plays: number } }
  | { type: "top_cover" | "top_original"; track: RewindTrackSnap | null; plays: number }
  /** Phase 33: who performed the covers you played most. */
  | { type: "favorite_cover_artist"; artist: RewindArtistSnap; plays: number; covers: number }
  /** Phase 33: the remix you played most. */
  | { type: "favorite_remix"; track: RewindTrackSnap | null; plays: number; remixers: string[] }
  | { type: "favorite_remixer"; name: string; plays: number }
  /** `count`: versions of one song you played or liked in the period (`played`, `liked`); Phase 18 reports counted the library's. */
  | { type: "most_versions"; title: string; original_artist: string | null; count: number; played?: number; liked?: number }
  /** Phase 43, the Rewind of one artist or genre: its part of all plays, and (an artist) its place among `among` artists. */
  | { type: "share_of_listening"; name: string; plays: number; of_plays: number; share: number; place: number | null; among: number | null }
  /** Phase 43, same: `count` of the `of` tracks played were new to the listener. */
  | { type: "tracks_discovered"; count: number; of: number }
  /** Phase 43, the Rewind of one artist: the first play ever known, in this period or before it. */
  | { type: "first_listen"; track: RewindTrackSnap | null; date: string; in_period: boolean };

export type RewindCardType = RewindCard["type"];

export interface RewindPersonality {
  code: string;
  name: string;
  summary: string;
  reasons: string[];
  runner_up: { code: string; name: string } | null;
  note: string;
}

/** Phase 43: what a Rewind is about when it isn't all of the listening. */
export interface RewindScope {
  kind: "artist" | "genre";
  id: string;
  name: string;
  artwork_id: string | null;
}

export interface RewindReport {
  version: number;
  kind: RewindKind;
  /** Phase 43: the artist or genre it's about; null for all listening. */
  scope?: RewindScope | null;
  /** Phase 43: the days it's compared with; `same_part`: a running period against the same part of the one before. */
  compared_with?: { first_day: string; last_day: string; same_part: boolean } | null;
  /** Phase 43: stored before this Sonara version, which counts some things differently (regenerating counts it again). */
  counted_before?: string | null;
  period: { key: string; start: string | null; end: string | null; first_day: string; last_day: string; days: number; tz: string };
  /** `unmatched_tracks` (Phase 43): those of `tracks` that aren't in the library. */
  totals: { listening_ms: number; plays: number; completed: number; skips: number; tracks: number; unmatched_tracks?: number; artists: number; albums: number; active_days: number };
  available: boolean;
  cards: RewindCard[];
  personality: RewindPersonality | null;
  /** Phase 27: the listener hid the personality (`preferences.rewind.show_personality = false`); it stays stored. */
  personality_hidden?: boolean;
  /** Phase 33: version insights the listener turned off (`preferences.rewind.hidden_cards`); they stay stored. */
  hidden_cards?: string[];
  metrics?: Record<string, unknown>;
  finalized: boolean;
  stored: boolean;
  generated_at: string;
  /** Phase 38: imported listening history now covers part of this stored report's period (regenerate to include it). */
  stale?: boolean;
  stale_at?: string | null;
  coverage?: StatsCoverage;
}

export interface RewindPeriods {
  tz: string;
  years: { year: number; plays: number; quarters: { quarter: number; plays: number }[]; months: { month: number; plays: number }[] }[];
  /** Phase 27: ISO weeks with listening, newest first (`year` is the ISO week-numbering year). */
  weeks?: RewindWeek[];
}

export interface RewindWeek {
  key: string;
  year: number;
  week: number;
  first_day: string;
  plays: number;
}

export interface RewindArchiveItem {
  period_key: string;
  kind: RewindKind;
  first_day: string;
  last_day: string;
  available: boolean;
  minutes: number;
  plays: number;
  artists: number;
  top_track: RewindTrackSnap | null;
  top_artist: RewindArtistSnap | null;
  personality: string | null;
  generated_at: string;
  /** Phase 43. */
  scope?: RewindScope | null;
  stale?: boolean;
  stale_at?: string | null;
  counted_before?: string | null;
}

export interface RewindPlaylist {
  key: string;
  name: string;
  description: string;
  track_ids: string[];
  track_count: number;
}

/** Phase 27: `frozen` = the tracks were stored with the finalized report (they change only on regeneration). */
export interface RewindPlaylists {
  items: RewindPlaylist[];
  frozen?: boolean;
}

export type QuizDifficulty = "easy" | "normal" | "hard" | "expert";

/** Phase 27: a quiz-scoped URL that sends just the clip (cut on the server, without tags); it never names the track. */
export interface QuizClip {
  url: string;
  duration_s: number;
}

/** Phase 27: questions come one at a time (GET /rewind/quizzes/{id}/questions/{n}) and reveal nothing of the answer. */
export interface QuizQuestion {
  index: number;
  type: string;
  prompt: string;
  media: { clip?: QuizClip; cover?: { url: string } };
  choices: { label: string }[];
}

export interface QuizAnswerRecord {
  question: number;
  choice: number;
  correct: boolean;
  points: number;
  elapsed_ms: number | null;
}

export interface RewindQuiz {
  id: string;
  period: string | null;
  difficulty: QuizDifficulty;
  challenge_id: string | null;
  time_bonus: boolean;
  /** Phase 27: a retake of a challenge; it never reaches the leaderboard. */
  practice: boolean;
  question_count: number;
  /** The first question not answered yet (`question_count` when every one is). */
  next_question: number;
  answers: QuizAnswerRecord[];
  score: number;
  correct: number;
  streak: number;
  finished_at: string | null;
}

export interface QuizAnswerResult {
  correct: boolean;
  correct_choice: number;
  explanation: string | null;
  points: number;
  score: number;
  streak: number;
  /** Phase 27: measured by the server from when the question was first served (null if it never was). */
  elapsed_ms?: number | null;
}

export interface QuizFinishResult {
  score: number;
  correct: number;
  questions: number;
  accuracy: number;
  best_streak: number;
  high_score: number;
  new_high_score: boolean;
  achievements: { code: string; name: string }[];
  /** Phase 27: a practice retake earns no achievements or high score and never reaches the leaderboard. */
  practice?: boolean;
  on_leaderboard?: boolean;
}

export interface RewindAchievements {
  items: { code: string; name: string; earned_at: string | null }[];
  high_scores: Partial<Record<QuizDifficulty, number>>;
}

export interface RewindChallenge {
  code: string;
  name: string;
  difficulty: QuizDifficulty;
  questions: number;
  expires_at: string | null;
  /** Phase 27: your first (ranked) attempt, null before you take it. */
  attempt?: { quiz_id: string; finished: boolean; score: number; correct: number; on_leaderboard: boolean; practice_attempts: number } | null;
}

// ---------------------------------------------------------------------------
// Phase 14: developer access, public profile, widgets, Now Playing

export interface NowPlaying {
  playing: boolean;
  status: "playing" | "paused" | "stopped";
  track: {
    id: string;
    title: string;
    artists: { id: string; name: string }[];
    album: { id: string; name: string; release_year: number | null; artwork_url: string | null } | null;
    duration_ms: number;
    genres: string[];
    explicit: boolean | null;
    url: string | null;
  } | null;
  playback: { position_ms: number; started_at: string | null; updated_at: string | null; playback_rate: number; shuffle: boolean; repeat: string; volume?: number } | null;
  music_video: { available: boolean };
  device?: { id: string; name: string; type: string } | null;
}

export interface PublicProfile {
  handle: string | null;
  now_playing: boolean;
  history: boolean;
  statistics: boolean;
  hide_explicit: boolean;
  hidden_artist_ids: string[];
  hidden_playlist_ids: string[];
  private_until: string | null;
  private_session: boolean;
}

export type PublicProfileUpdate = Partial<Omit<PublicProfile, "private_until" | "private_session">> & { private_minutes?: number };

export type ApiScope = "playback:read" | "playback:write" | "library:read" | "library:write" | "playlists:read" | "playlists:write" | "statistics:read" | "downloads:read" | "downloads:write" | "imports:write" | "library:scan" | "inbox:write" | "flow:run" | "visualizer:read";

export interface ApiKey {
  id: string;
  name: string;
  prefix: string;
  scopes: string[];
  created_at: string;
  last_used_at: string | null;
  expires_at: string | null;
  revoked_at: string | null;
}

export interface WidgetOptions {
  theme: "dark" | "light";
  background: string | null;
  transparent: boolean;
  accent: string;
  radius: number;
  layout: "compact" | "expanded";
  font: string;
  show_artwork: boolean;
  show_progress: boolean;
  show_artist: boolean;
  show_album: boolean;
  show_duration: boolean;
  when_idle: "last_played" | "message" | "hide";
  idle_message: string;
  link_back: boolean;
}

export interface Widget {
  id: string;
  name: string;
  prefix: string;
  /** `wgt_…`, the public identifier in embed URLs; null once revoked. */
  token: string | null;
  options: WidgetOptions;
  allowed_domains: string[];
  created_at: string;
  last_used_at: string | null;
  revoked_at: string | null;
}

// ---------------------------------------------------------------------------
// Phase 15: music services

export interface MusicProvider {
  id: string;
  name: string;
  description: string;
  available: boolean;
  enabled: boolean;
  capabilities: string[];
  requires: string | null;
  terms: string;
  health: { last_success_at?: string | null; last_error?: string | null; last_error_at?: string | null; requests?: number };
  reason: string | null;
}

export interface ServiceTrack {
  provider: string;
  id: string;
  title: string;
  artists: string[];
  album: string | null;
  duration_ms: number | null;
  isrc: string | null;
  explicit: boolean | null;
  release_year: number | null;
  url: string | null;
  artwork_url: string | null;
  preview_url: string | null;
}

export interface LinkPreview {
  provider: string;
  kind: "track" | "album" | "artist" | "playlist";
  id: string;
  url: string;
  name: string;
  owner: string | null;
  artwork_url: string | null;
  total: number;
  shown: number;
  counts: { matched: number; review: number; unmatched: number };
  items: { track: ServiceTrack; match: { status: "matched" | "review" | "unmatched"; track_id: string | null; score: number | null; identifier: string | null } }[];
  importable: boolean;
  /** The link can also be followed as a subscription (a playlist, channel or feed checked on a schedule). */
  subscribable?: boolean;
}

export interface TrackIdentifiers {
  track_id: string;
  isrc: string | null;
  musicbrainz_recording_id: string | null;
  fingerprinted: boolean;
  external_ids: { provider: string; id: string; url: string | null; source: string | null }[];
}

export interface HistoryImportStatus {
  state: "queued" | "running" | "paused" | "completed" | "failed";
  provider: string;
  username: string | null;
  fetched: number;
  added: number;
  /** Listens already in Sonara (imported before, or the same play from another source or this server). */
  already_known: number;
  /** Phase 38: listens matched to a play already in Sonara (part of `already_known`). */
  merged?: number;
  /** Imported plays of recordings not in the library (kept, linked when the recording arrives). */
  unmatched: number;
  error?: string | null;
  /** Phase 38: the personal Sonara Migration job doing the import. */
  job_id?: UUID;
  source_id?: UUID | null;
  started_at?: ISODateTime;
  finished_at?: ISODateTime | null;
}

// ---------------------------------------------------------------------------
// Phase 16: music videos

export type VideoKind = "official" | "lyric" | "live" | "acoustic" | "visualizer" | "user" | "alternate";

export type VideoSource = "youtube" | "vimeo" | "dailymotion" | "local" | "upload";
export type EmbeddedPlayback = { type: "youtube" | "vimeo" | "dailymotion"; embed_url: string; watch_url: string };
export type FilePlayback = { type: "file"; stream_url: string; direct: boolean; qualities: string[]; width: number | null; height: number | null };

/** Phase 23: captions of a local or uploaded video; `url` serves WebVTT. */
export interface VideoCaption {
  id: string;
  language: string | null;
  label: string;
  source: "sidecar" | "embedded" | "upload" | (string & {});
  url: string;
}

export interface Video {
  id: string;
  title: string;
  artist: string | null;
  kind: VideoKind | (string & {});
  source: VideoSource | (string & {});
  official: boolean;
  channel: string | null;
  duration_ms: number | null;
  /** Phase 43: watched for this long, it's a play (`POST /videos/{id}/plays`). */
  counts_after_ms?: number;
  thumbnail_artwork_id: string | null;
  thumbnail_url: string | null;
  local_copy: boolean;
  playback: EmbeddedPlayback | FilePlayback;
  /** Local and uploaded videos only (embedded players show their own). */
  captions?: VideoCaption[];
}

/** Phase 23: `GET /videos/hardware`. */
export type HardwareAcceleration = "none" | "nvenc" | "qsv" | "vaapi" | "videotoolbox";

export interface VideoHardware {
  ffmpeg: boolean;
  /** Which hardware H.264 encoders this FFmpeg build has (whether the hardware works is only known by converting). */
  encoders: Partial<Record<Exclude<HardwareAcceleration, "none">, boolean>>;
  selected: HardwareAcceleration | (string & {});
  vaapi_device: string;
  vaapi_device_present: boolean;
  last_problem: { at: string | null; message: string } | null;
}

export interface VideoLink {
  video: Video;
  status: "suggested" | "confirmed" | "rejected";
  confidence: number | null;
  same_recording: boolean;
  sync_offset_ms: number;
  is_default: boolean;
  decided_at: string | null;
}

export interface VideosSummary {
  enabled: boolean;
  videos_dir: string;
  ffmpeg_available: boolean;
  used_bytes: number;
  quota_bytes: number;
  files: number;
  linked_tracks: number;
  suggestions: number;
}

export interface VideoPreferences {
  prefer_video: boolean;
  auto_acquire: "never" | "requested" | "liked" | "playlists" | "artists";
  playlist_ids: string[];
  artist_ids: string[];
  quality: "auto" | "original" | "1080p" | "720p" | "480p";
}

export interface VideoSettings {
  enabled: boolean;
  auto_match: boolean;
  allow_uploads: boolean;
  max_upload_mb: number;
  quota_gb: number;
  transcode: boolean;
  /** Phase 23: the H.264 encoder for conversions (software fallback when it fails). */
  hardware_acceleration: HardwareAcceleration;
}

// ---------------------------------------------------------------------------
// Phase 17: workspace and library sidebar

/**
 * `blend` (Phase 42): a Blend you're in; everyone in it has it in their library. `visualizer` (Phase 44): a preset you
 * pinned (`key` "visualizer:<ref>"; `id` is null for one that comes with Sonara).
 */
export type LibraryKind = "liked" | "playlist" | "smart_playlist" | "blend" | "folder" | "album" | "artist" | "genre" | "page" | "divider" | "visualizer";
export type LibraryFilter = "all" | "playlists" | "albums" | "artists" | "genres" | "folders" | "smart" | "downloads";
export type LibrarySort = "custom" | "recent_played" | "recent_added" | "alphabetical" | "creator" | "most_played";
export type LibraryAction = "play" | "shuffle" | "pin" | "unpin" | "rename" | "edit" | "move" | "share" | "duplicate" | "remove" | "delete" | "open";

export interface LibraryEntry {
  key: string;
  kind: LibraryKind | (string & {});
  id: string | null;
  title: string;
  subtitle: string | null;
  description: string | null;
  artwork_url: string | null;
  cover_urls: string[];
  folder_id: string | null;
  position: number | null;
  pinned: boolean;
  creator: string | null;
  is_owner: boolean;
  track_count: number | null;
  duration_ms: number | null;
  added_at: string | null;
  last_played_at: string | null;
  play_count: number;
  hidden: boolean;
  actions: (LibraryAction | (string & {}))[];
  /** For page shortcuts: the destination it opens. */
  destination: Destination | null;
  /** Albums: the release year. */
  year?: number | null;
  /** Artists: followed for new releases (the artist page's Follow). */
  followed?: boolean;
  /** Albums, artists and playlists saved to the library. */
  saved?: boolean;
}

/** POST /me/library/move: reorder, move into a folder (`folder_id`), or pin/unpin by dragging (`pinned`). */
export interface LibraryMove {
  key: string;
  before?: string;
  after?: string;
  folder_id?: string | null;
  pinned?: boolean;
}

export interface Destination {
  id: string;
  key: string;
  title: string;
  group: "library" | "management" | "settings" | "administration" | (string & {});
  description: string;
  added: boolean;
}

export type LeftMode = "collapsed" | "compact" | "standard" | "expanded";
/** Phase 24: `library` is the Your Library sidebar; `simple` lists the main pages and your playlists as plain text. */
export type LeftStyle = "library" | "simple";
export type RightView = "now_playing" | "queue" | "lyrics" | "video" | "details" | "artist" | "related" | "history" | "module";

export interface WorkspaceLayout {
  left: { style: LeftStyle; mode: LeftMode; view: "list" | "detailed" | "grid"; width: number };
  right: { open: boolean; view: RightView; module_panel: string | null; width: number };
  player: "bar" | "fullscreen";
  density: "comfortable" | "compact";
  /** Phase 26: or a module page as Home (`module:<id>:<item>`, a sidebar item's key). */
  home: "default" | "discovery" | "library" | "management" | `module:${string}`;
}

export interface WorkspacePanels {
  library?: { filter?: LibraryFilter; sort?: LibrarySort; expanded_folders?: string[]; recent_open?: boolean };
  mobile_nav?: { tabs?: string[] };
  top_nav?: { show_device_indicator?: boolean };
}

export interface Workspace {
  layout: WorkspaceLayout;
  active_layout_id: string | null;
  layouts: { id: string; name: string; preset: string | null; active: boolean; config: WorkspaceLayout; updated_at: string }[];
  presets: { id: string; name: string; description: string; config: WorkspaceLayout }[];
  panels: WorkspacePanels;
  /** Phase 43 (absent on older servers): whether Sonara Insights is on for the server and for you. Else Statistics is in its place. */
  insights?: boolean;
}


// ---------------------------------------------------------------------------
// Phase 18: recording versions and relationships

export interface VersionType {
  slug: string;
  name: string;
  description: string;
  category: "original" | "edit" | "performance" | "arrangement" | "derivative" | "release" | "other" | (string & {});
  same_performance: boolean;
  builtin: boolean;
  browsable: boolean;
  track_count: number;
  /** Phase 33: words that name a custom or module type in titles. */
  keywords?: string[];
  /** Phase 33: the module that registered the type. */
  module_id?: string | null;
  /** Phase 33: false while that module is switched off or removed (kept, but not offered). */
  active?: boolean;
}

/** Phase 33: one source that agreed on a version type. */
export interface VersionEvidence {
  origin: "title" | "source_title" | "tags" | "musicbrainz" | "provider" | "audio" | "module" | (string & {});
  confidence: number;
  evidence?: string | null;
  module_id?: string | null;
}

export interface TrackVersionType {
  slug: string;
  status: "suggested" | "confirmed" | "rejected" | (string & {});
  origin: string;
  confidence: number | null;
  evidence: unknown;
  /** Phase 33: every source that agreed, best first. */
  sources?: VersionEvidence[];
  module_id?: string | null;
}

/** Phase 33: something Sonara measured between two recordings. */
export interface Similarity {
  method: "fingerprint" | "tempo" | "fp_adjusted" | (string & {});
  score: number;
  details: Record<string, unknown>;
  computed_at: string;
}

export interface RecordingCredit {
  id: string;
  name: string;
  role: string;
  artist_id: string | null;
  /** user | title | source_title | tags | musicbrainz | source (what an upload said) | derived */
  origin: string;
  verified: boolean;
  confidence?: number;
  evidence?: string | null;
}

export interface CompositionRef {
  id: string;
  title: string;
  original_artist: string | null;
  musicbrainz_work_id: string | null;
  verified: boolean;
}

export interface Relationship {
  id: string;
  kind: "recording_of" | "derived_from";
  status: "suggested" | "confirmed" | "rejected";
  origin: "auto" | "user" | "musicbrainz" | (string & {});
  method: string | null;
  confidence: number | null;
  evidence: unknown;
  track_id: string;
  composition: CompositionRef | null;
  related_track: ApiTrack | null;
  track: ApiTrack | null;
  created_at: string;
  similarity?: Similarity[];
}

export interface GenreSuggestion {
  id: string;
  name: string;
  slug: string;
  reason: "original_recording" | "version_type" | (string & {});
  confidence: number;
  evidence: string | null;
}

export interface VersionCompare {
  track_id: string;
  other_id: string;
  similarity: Similarity[];
  relationships: Relationship[];
}

export interface TrackVersions {
  track_id: string;
  types: TrackVersionType[];
  credits: RecordingCredit[];
  credits_locked: boolean;
  compositions: Relationship[];
  derived_from: { relationship: Relationship; track: ApiTrack | null; similarity?: Similarity[] }[];
  derivatives: { relationship: Relationship; track: ApiTrack | null; similarity?: Similarity[] }[];
  other_versions: { track: ApiTrack; types: string[]; relation: "original" | "version" | (string & {}); status: string; relationship_id: string | null; confidence: number | null; similarity?: Similarity[] }[];
  original: { track: ApiTrack | null; missing: boolean; title: string | null; artist: string | null };
  /** Phase 33: where the recording came from, and genres suggested from its relationships. */
  source_title?: string | null;
  source_description?: string | null;
  genre_suggestions?: GenreSuggestion[];
}

export interface CompositionDetail extends CompositionRef {
  iswc: string | null;
  language: string | null;
  notes: string | null;
  origin: string;
  original_track: ApiTrack | null;
  artists: { name: string; role: string; artist_id: string | null }[];
  genres: { id: string; name: string; slug: string; source: string }[];
  recordings: { track: ApiTrack; types: string[]; relation: string; status: string; plays: number }[];
  plays: number;
}

export interface ArtistVersions {
  own: ApiTrack[];
  remixes_by: ApiTrack[];
  covers_by: ApiTrack[];
  covers_of: ApiTrack[];
  related: ApiTrack[];
}

export interface VersionPreferences {
  mode: "include_all" | "prefer_original" | "prefer_types";
  preferred_types: string[];
  excluded_types: string[];
  explicit: "any" | "explicit" | "clean";
  separate_versions: boolean;
  substitute_in_imports: boolean;
}

export interface VersionsSettings {
  enabled: boolean;
  use_musicbrainz: boolean;
  tempo_detection: boolean;
  type_auto_confirm: number;
  auto_confirm: number;
  review_floor: number;
  max_title_group: number;
  /** Phase 33: pairs compared by sound each pass (0: off). */
  audio_matches_per_run?: number;
}

export interface CompositionStat {
  composition: CompositionRef;
  plays: number;
  recordings: { track: ApiTrack; plays: number }[];
}

// --- Phase 19: modules and event webhooks ---------------------------------------------------------------------------

export type ModuleStatus = "registered" | "enabled" | "disabled" | "incompatible";
export type ModuleHealth = "unknown" | "healthy" | "degraded" | "unhealthy";

export interface ModulePermission {
  id: string;
  description: string;
  /** requested | granted | denied */
  status: string;
  decided_at: ISODateTime | null;
}

export interface ModuleCapability {
  id: string;
  interface: string;
}

export interface ModuleSummary {
  id: string;
  name: string;
  description: string;
  author: string;
  license: string;
  homepage: string | null;
  repository: string | null;
  version: string;
  update_available: string | null;
  /** container | remote | static (Phase 26: interface only, no service). */
  runtime: "container" | "remote" | "static" | (string & {});
  /** Null for static modules. */
  entrypoint: string | null;
  manifest_url: string | null;
  capabilities: ModuleCapability[];
  status: ModuleStatus;
  official: boolean;
  health: ModuleHealth;
  health_checked_at: ISODateTime | null;
  health_detail: string | null;
  last_error: string | null;
  permissions: ModulePermission[];
  events: string[];
  warnings: string[];
  problems: string[];
  /** Phase 27: what the manifest says about network access (Sonara can't enforce it). Older servers leave it out. */
  network?: ModuleNetwork;
  enabled_at: ISODateTime | null;
  created_at: ISODateTime;
  updated_at: ISODateTime;
}

/** Phase 27: the manifest's `network` field as Sonara reports it; `enforced` is always false (Sonara doesn't run modules). */
export interface ModuleNetwork {
  required: boolean;
  enforced: boolean;
  note: string;
}

/**
 * Phase 27: a settings panel. With `source`: the module's blocks for each person (Settings → Module settings).
 * Without: the module's own settings form (`config_schema`), listed to administrators only.
 */
export interface ModuleSettingsPanel extends ModuleExtensionItem {
  source?: string | null;
}

/** Phase 27: an audio analysis result a module stored for a track (`GET /tracks/{id}/analysis/modules`). */
export interface ModuleAnalysisResult {
  module_id: string;
  module: string;
  module_version: string;
  values: {
    bpm?: number;
    key?: string;
    mode?: "major" | "minor";
    energy?: number;
    danceability?: number;
    valence?: number;
    acousticness?: number;
    instrumentalness?: number;
    speechiness?: number;
    loudness_lufs?: number;
    confidence?: number;
    labels?: string[];
    extra?: Record<string, string | number | boolean>;
  };
  /** Where Sonara's own analysis has a different value (Sonara's is the one used). */
  conflicts: { field: string; module: string | number; sonara: string | number }[];
  updated_at: ISODateTime;
}

export interface ConfigFieldSpec {
  type: "string" | "integer" | "number" | "boolean";
  title: string;
  description?: string | null;
  default?: unknown;
  enum?: (string | number)[] | null;
  minimum?: number | null;
  maximum?: number | null;
  max_length?: number | null;
  pattern?: string | null;
  secret?: boolean;
  required?: boolean;
}

export interface ModuleExtensionItem {
  id: string;
  title: string;
  description?: string | null;
  permission?: string | null;
}

export type ModuleTargetType = "track" | "album" | "artist" | "playlist";

/**
 * Phase 26: pages, cards, panels and slots have either `source` (declarative blocks fetched through Sonara) or
 * `component` (the id of one of the same module's `embed` custom components).
 */
export interface ModuleContentItem extends ModuleExtensionItem {
  source?: string | null;
  component?: string | null;
}

export interface ModuleSidebarItem extends ModuleContentItem {
  icon?: string | null;
  /** module:<module id>:<item id> (only in GET /modules/extensions). */
  key?: string;
}

export interface ModuleCard extends ModuleContentItem {
  refresh_s?: number;
}

/** Phase 26: the web app's places a module can put content in (MODULES.md "Slots"). */
export type ModuleSlotName =
  | "home.top"
  | "home.bottom"
  | "library.top"
  | "search.top"
  | "stats.top"
  | "stats.bottom"
  | "queue.top"
  | "album.header"
  | "album.footer"
  | "artist.header"
  | "artist.footer"
  | "playlist.header"
  | "playlist.footer"
  | "track.details"
  | "now_playing.top"
  | "now_playing.bottom"
  | "player.extra"
  | "full_screen.bottom";

export type ModuleSlotContext = "track_id" | "album_id" | "artist_id" | "playlist_id";

export interface ModuleSlot extends ModuleCard {
  slot: ModuleSlotName;
  /** The query parameter the slot's content is asked for with (null: none). Only in GET /modules/extensions. */
  context?: ModuleSlotContext | null;
}

/** Phase 26: marks and ranges on the seek bar for the playing track. */
export interface ModuleMarkersItem extends ModuleExtensionItem {
  source: string;
}

export type ComponentTarget = "embed" | "seek_bar" | "visualizer" | "artwork" | "background";
export type ComponentCapability =
  | "playback.state"
  | "playback.control"
  | "track.waveform"
  | "audio.spectrum"
  /** Phase 44: levels, bands, waveform and beats, for components of target `visualizer`. */
  | "audio.analysis"
  | "navigate"
  | "module.actions"
  | "storage";

/** Phase 26: a module's custom component (its own HTML/CSS/JS in a sandboxed frame; needs `ui:custom_code`). */
export interface ModuleComponent {
  id: string;
  title: string;
  description?: string | null;
  target: ComponentTarget;
  entry: string;
  /** Only in GET /modules/extensions: the sandboxed entry page. Its token changes daily. */
  url?: string;
  /** In GET /modules/extensions: already filtered for this person. */
  capabilities: ComponentCapability[];
  /** Embeds: starting height (40–1200). */
  height: number;
  permission?: string | null;
}

/** `GET /modules/{id}/markers/{item}`. */
export interface SeekBarMarker {
  position_ms: number;
  label: string;
  kind: "chapter" | "cue" | "highlight";
}

export interface SeekBarRange {
  start_ms: number;
  end_ms: number;
  label: string;
  tone: UiTone;
}

export interface MarkerSet {
  markers: SeekBarMarker[];
  ranges: SeekBarRange[];
}

/** Phase 26 (administrators): whether a module's custom component files are here. */
export interface ModuleAssets {
  declared: number;
  stored: number;
  version: string | null;
  error: string | null;
  /** The `base_url` they come from, "module" (from the module itself) or null (no files declared). */
  source: string | null;
  /** Whether a permission that needs them is granted: `ui:custom_code`, or `visualizer:extend` for presets. */
  allowed: boolean;
}

export interface ModuleContextAction extends ModuleExtensionItem {
  targets: ModuleTargetType[];
  action: string;
  confirm?: string | null;
  destructive?: boolean;
}

/** Phase 19 follow-up: actions a module page's buttons run (no targets). */
export interface ModulePageAction extends ModuleExtensionItem {
  action: string;
  confirm?: string | null;
  destructive?: boolean;
}

export interface ModuleImportProvider extends ModuleExtensionItem {
  action: string;
  input: "url" | "text" | "none";
}

export interface ModuleMetadataFieldSpec extends ModuleExtensionItem {
  entity: "track" | "album" | "artist";
  type: "text" | "number" | "url" | "date";
}

export interface ModuleTheme {
  id: string;
  name: string;
  mode: "dark" | "light";
  colors: Record<string, string>;
}

export interface ModuleFrontend {
  sidebar?: ModuleSidebarItem[];
  settings_panels?: ModuleSettingsPanel[];
  dashboard_cards?: ModuleCard[];
  context_actions?: ModuleContextAction[];
  import_providers?: ModuleImportProvider[];
  page_actions?: ModulePageAction[];
  discovery_sections?: ModuleCard[];
  metadata_fields?: ModuleMetadataFieldSpec[];
  rewind_cards?: ModuleCard[];
  right_panels?: ModuleCard[];
  themes?: ModuleTheme[];
  slots?: ModuleSlot[];
  seek_bar_markers?: ModuleMarkersItem[];
  components?: ModuleComponent[];
}

export interface ModuleDetail extends ModuleSummary {
  config_schema: Record<string, ConfigFieldSpec>;
  /** Secret values come back as "••••••". */
  config: Record<string, unknown>;
  frontend: ModuleFrontend;
  provider: Record<string, unknown> | null;
  versions: { version: string; checksum: string; source: string; installed_at: ISODateTime }[];
  /** Phase 26: custom component files. */
  assets?: ModuleAssets;
}

export interface ManifestReport {
  manifest: { id: string; name: string; version: string; description?: string; author?: string; license?: string; entrypoint?: string; runtime?: string; frontend?: ModuleFrontend } & Record<string, unknown>;
  compatible: boolean;
  problems: string[];
  warnings: string[];
  permissions: { id: string; description: string }[];
  capabilities: ModuleCapability[];
  events: string[];
  /** Phase 27 (older servers leave it out). */
  network?: ModuleNetwork;
}

export type ManifestSource = { manifest: Record<string, unknown> } | { manifest_url: string };

/** `GET /modules/registry/{id}/preview`: a release's manifest, downloaded and checked like an install (nothing is registered). */
export interface RegistryModulePreview extends ManifestReport {
  id: string;
  version: string;
  directory: string;
  official: boolean;
  manifest_sha256: string;
  signature_checked: boolean;
}

export interface ModuleExtensions {
  module: { id: string; name: string; version: string; health: ModuleHealth; runtime?: string };
  sidebar: ModuleSidebarItem[];
  settings_panels: ModuleSettingsPanel[];
  dashboard_cards: ModuleCard[];
  context_actions: ModuleContextAction[];
  import_providers: ModuleImportProvider[];
  page_actions: ModulePageAction[];
  discovery_sections: ModuleCard[];
  metadata_fields: ModuleMetadataFieldSpec[];
  rewind_cards: ModuleCard[];
  right_panels: ModuleCard[];
  themes: ModuleTheme[];
  /** Phase 26 (older servers leave these out). */
  slots?: ModuleSlot[];
  seek_bar_markers?: ModuleMarkersItem[];
  components?: ModuleComponent[];
}

export type UiTone = "neutral" | "good" | "warning" | "bad";

/** Blocks allowed inside `columns` (no columns in columns). */
export type UiInnerBlock =
  | { type: "heading"; text: string }
  | { type: "text"; text: string }
  | { type: "stats"; items: { label: string; value: string; hint?: string | null }[] }
  | { type: "list"; items: { title: string; subtitle?: string | null; href?: string | null; track_id?: string | null; badge?: string | null }[] }
  | { type: "table"; columns: string[]; rows: string[][] }
  | { type: "tracks"; track_ids: string[] }
  | { type: "badge"; text: string; tone?: UiTone }
  | { type: "link"; text: string; href: string }
  | { type: "button"; text: string; action: string }
  | { type: "divider" }
  // Phase 26
  | { type: "chips"; items: { text: string; href?: string | null }[] }
  | { type: "properties"; items: { label: string; value: string; href?: string | null }[] }
  | { type: "progress"; label: string; value: number; max: number; hint?: string | null }
  | { type: "callout"; tone?: UiTone; title?: string | null; text: string }
  | { type: "albums"; album_ids: string[] }
  | { type: "artists"; artist_ids: string[] }
  | { type: "input"; action: string; placeholder?: string; button: string; value?: string | null };

/** Declarative interface blocks sent by modules (never HTML). */
export type UiBlock = UiInnerBlock | { type: "columns"; columns: UiInnerBlock[][] };

export interface UiPage {
  title?: string | null;
  blocks: UiBlock[];
  refresh_s?: number | null;
}

export interface ModuleActionResult {
  message: string;
  blocks: UiBlock[];
}

export interface ModuleFieldValue {
  module_id: string;
  module: string;
  id: string;
  label: string;
  type: "text" | "number" | "url" | "date";
  description: string | null;
  value: string | null;
}

export interface ModuleLogEntry {
  kind: string;
  status: string;
  detail: string | null;
  duration_ms: number | null;
  created_at: ISODateTime;
}

export interface HookDelivery {
  id: UUID;
  event_id: string;
  event_type: string;
  /** pending | delivered | retrying | failed | skipped */
  status: string;
  attempts: number;
  response_status: number | null;
  error: string | null;
  duration_ms: number | null;
  next_attempt_at: ISODateTime | null;
  created_at: ISODateTime;
  delivered_at: ISODateTime | null;
}

export interface ModuleConnection {
  module_id: string;
  api_url: string | null;
  api_key: string | null;
  secret: string;
  granted: string[];
  scopes: string[];
  signature: string;
}

export interface EventWebhook {
  id: UUID;
  name: string;
  url_hint: string;
  event_types: string[];
  enabled: boolean;
  failures: number;
  last_status: string | null;
  last_error: string | null;
  last_delivery_at: ISODateTime | null;
  created_at: ISODateTime;
  /** Only in the answer to creating it. */
  secret?: string | null;
}

export interface EventTypeInfo {
  type: string;
  scope: "user" | "system";
}

// --- Phase 20: the compilation importer ---------------------------------------------------------------------------

export interface TrackSegment {
  source_track_id: UUID;
  start_ms: number;
  end_ms: number;
  source_stream_url: string;
  /** The original recording's title ("Part of …"). */
  source_title?: string | null;
}

export type CompilationStatus = "draft" | "processing" | "completed" | "failed" | "cancelled";
export type ChapterStatus = "pending" | "done" | "duplicate" | "failed" | "skipped";

export interface CompilationChapterIn {
  start_ms: number;
  end_ms: number;
  title: string | null;
  artist: string | null;
  album: string | null;
  excluded: boolean;
  uncertain: boolean;
}

export interface CompilationChapter extends CompilationChapterIn {
  id: UUID;
  position: number;
  status: ChapterStatus | string;
  track_id: UUID | null;
  error: string | null;
}

export interface CompilationSource {
  kind: "track" | "url" | string;
  track_id: UUID | null;
  url: string | null;
  provider: string | null;
  download_job_id: UUID | null;
  title: string;
  duration_ms: number | null;
  status: "downloading" | "ready" | "failed" | string;
  error: string | null;
  stream_url: string | null;
  has: { chapters: boolean; cue: boolean; description: boolean };
  description: string | null;
  /** The file was downloaded by this import itself, so it may be removed after a verified split. */
  removable: boolean;
}

export interface CompilationReport {
  mode?: "virtual" | "split";
  created?: number;
  duplicates?: number;
  failed?: number;
  excluded?: number;
  playlist_id?: string | null;
  original?: string;
  /** What was asked for the original (it is kept when the split wasn't complete and verified). */
  original_requested?: "keep" | "archive" | "remove";
  verified?: boolean;
  root?: string;
  cancelled?: boolean;
  /** Tracks without a confident artist ("Unknown Artist"), and how many were queued for recognition. */
  unidentified?: number;
  recognition_queued?: number;
  /** Virtual tracks replaced by the files made from them (a "turn into files" split). */
  retired_virtual?: number;
  /** On a virtual import whose parts were turned into files: that split import. */
  materialized_into?: string;
}

export interface CompilationImport {
  id: UUID;
  name: string;
  album: string | null;
  album_artist: string | null;
  /** Chapters without an artist of their own are by the album artist. */
  same_artist: boolean;
  chapter_origin: string | null;
  mode: "virtual" | "split" | null;
  status: CompilationStatus;
  options: { root_id?: string | null; original?: string; create_playlist?: boolean; accurate?: boolean; skip_duplicates?: boolean; materialize_of?: string };
  playlist_id: UUID | null;
  report: CompilationReport;
  error: string | null;
  source: CompilationSource;
  chapters: CompilationChapter[];
  created_at: ISODateTime;
  started_at: ISODateTime | null;
  finished_at: ISODateTime | null;
}

export interface CompilationResult {
  compilation: CompilationImport;
  warnings: string[];
  errors: string[];
  /** How a pasted tracklist's times were read. */
  times?: "starts" | "lengths" | null;
}

/** GET /compilations/options: what the importer can do on this server. */
export interface CompilationOptions {
  enabled: boolean;
  default_mode: "virtual" | "split";
  ffmpeg: boolean;
  min_segment_s: number;
  tracklist_providers: { id: string; name: string }[];
}

export type TracklistTimes = "auto" | "starts" | "lengths";
export type CompilationDetectMethod = "silence" | "transitions" | "album" | "durations";

export interface CompilationProcessBody {
  mode: "virtual" | "split";
  root_id?: string | null;
  original: "keep" | "archive" | "remove";
  create_playlist: boolean;
  accurate: boolean;
  skip_duplicates: boolean;
}

export interface CompilationsSettings {
  enabled: boolean;
  default_mode: "virtual" | "split";
  min_segment_s: number;
  silence_noise_db: number;
  silence_min_ms: number;
}

// --- Phase 21: external discovery, the wishlist and original recordings ----------------------------------------------

export interface ExternalLink {
  provider: string;
  name: string;
  url: string;
}

export interface ExternalRecording {
  id: UUID;
  title: string;
  artists: string[];
  album: string | null;
  duration_ms: number | null;
  release_year: number | null;
  explicit: boolean | null;
  artwork_url: string | null;
  preview_url: string | null;
  genres: string[];
  links: ExternalLink[];
  local_track_id: UUID | null;
  /** Phase 27: MusicBrainz can be asked for its music video (it has an ISRC or a MusicBrainz id). */
  can_find_video?: boolean;
}

export interface DiscoveryCandidate {
  id: UUID;
  section: string;
  seed: string | null;
  score: number;
  confidence: number | null;
  reasons: { code: string; text: string }[];
  providers: string[];
  status: string;
  recording: ExternalRecording;
  related_track_id: UUID | null;
  local_track: ApiTrack | null;
  wishlisted: boolean;
}

export interface DiscoverySection {
  id: string;
  section: string;
  seed: string | null;
  title: string;
  subtitle: string;
  items: DiscoveryCandidate[];
}

export interface ExternalDiscover {
  generated_at: string | null;
  enabled: boolean;
  sources: { id: string; name: string }[];
  sections: DiscoverySection[];
}

export type DiscoveryFeedbackAction = "like" | "dislike" | "heard" | "own" | "not_interested" | "hide" | "more" | "less";

export interface DiscoveryFeedback {
  id: UUID;
  subject: "recording" | "artist" | "genre" | string;
  subject_key: string;
  label: string | null;
  action: DiscoveryFeedbackAction | string;
  created_at: ISODateTime;
}

export type OriginalMode = "disabled" | "suggest" | "ask" | "wishlist" | "auto";

export interface ExternalDiscoveryPreferences {
  enabled: boolean;
  interests: { genres?: string[]; artists?: string[]; languages?: string[]; periods?: string[] };
  providers: string[];
  exclude_owned: boolean;
  auto_acquire: boolean;
  original_mode: OriginalMode;
  original_overrides: Record<string, OriginalMode>;
  reverse_enabled: boolean;
  reverse_types: string[];
  reverse_max_per_composition: number;
  auto_per_day: number;
  min_confidence: number;
  /** Phase 33: a weekly limit next to the daily one (automatic originals and other versions). */
  auto_per_week?: number;
  /** Phase 33: acquire the best versions reverse discovery finds (within the limits). */
  reverse_acquire?: boolean;
  /** Phase 33, read-only: the administrator's default original modes apply (you never chose your own). */
  original_defaults?: boolean;
  /** Phase 33, read-only: the administrator's floor and caps. */
  limits?: { min_confidence_floor?: number; max_auto_per_day?: number; max_auto_per_week?: number };
}

export type WishlistStatus = "interested" | "searching" | "source_available" | "awaiting_approval" | "queued" | "processing" | "added" | "unavailable" | "dismissed";

/** Phase 27: a source the last search found for a wishlist entry; only `authorized` ones can be requested. */
export interface WishlistSourceCandidate {
  url: string;
  provider: string;
  provider_name: string;
  title: string;
  artist: string | null;
  channel: string | null;
  duration_s: number | null;
  score: number;
  authorized: boolean;
  note: string | null;
}

export interface WishlistEntry {
  id: UUID;
  title: string;
  artists: string[];
  album: string | null;
  duration_ms: number | null;
  status: WishlistStatus | string;
  origin: "discovery" | "original" | "manual" | "rule" | string;
  source_url: string | null;
  message: string | null;
  note: string | null;
  download_job_id: UUID | null;
  recording: ExternalRecording | null;
  track: ApiTrack | null;
  related_track_id: UUID | null;
  created_at: ISODateTime;
  resolved_at: ISODateTime | null;
  source_candidates?: WishlistSourceCandidate[];
  searched_at?: ISODateTime | null;
  automatic?: boolean;
}

/** Phase 27: what each music service can supply to Discover, or why it can't. */
export interface DiscoverySourceInfo {
  id: string;
  name: string;
  discovery: boolean;
  enabled: boolean;
  offers: string[];
  reason: string | null;
}

export interface DiscoverySources {
  items: DiscoverySourceInfo[];
  signals: { languages: boolean; eras: boolean; similar_songs: boolean; moods: boolean; periods: boolean };
}

export interface RecordingVideos {
  items: { source: string; video_id: string; url: string; embed_url: string }[];
  reason: string | null;
}

export interface FollowedArtist {
  id: UUID;
  name: string;
  artist_id: UUID | null;
  provider: string | null;
  external_id: string | null;
  artwork_url: string | null;
  created_at: ISODateTime;
}

export interface OriginalInfo {
  status: "in_library" | "missing" | "not_a_version";
  title: string | null;
  artist: string | null;
  original_track: ApiTrack | null;
  mode: OriginalMode | string;
  candidates: DiscoveryCandidate[];
  wishlist: WishlistEntry | null;
  /** Phase 33: the stored missing-original record (absent on older servers). */
  record_status?: MissingOriginalStatus | null;
  /** Where the original's identity comes from; `none` means only the title is known (not established). */
  identity?: OriginalIdentity | null;
  established?: boolean;
  confirmed?: boolean;
  earliest?: RecordingRef | null;
  best_known?: RecordingRef | null;
  direct_source?: RecordingRef | null;
  last_searched_at?: ISODateTime | null;
}

/** Phase 33: missing originals (§48.12). */
export type MissingOriginalStatus = "missing" | "candidate" | "wishlisted" | "acquiring" | "resolved" | "ignored" | "rejected";
/** `person`: only the title was known until someone confirmed or chose the original. */
export type OriginalIdentity = "musicbrainz" | "cover_artist" | "credit" | "performer" | "person" | "none";

/** A recording of the song told apart from the others (earliest known, best known, the direct source). */
export interface RecordingRef {
  recording_id: string | null;
  title: string;
  artists: string[];
  release_year: number | null;
  provider: string | null;
  external_id: string | null;
  why: string | null;
}

export interface MissingOriginal {
  track: ApiTrack;
  version_types: string[];
  /** `derived_from`: made from the original (an edit, a remix); `recording_of`: another performance of the song. */
  relationship: "derived_from" | "recording_of";
  status: MissingOriginalStatus;
  original_title: string | null;
  original_artist: string | null;
  identity: OriginalIdentity | null;
  established: boolean;
  candidate: DiscoveryCandidate | null;
  confidence: number | null;
  confirmed: boolean;
  /** Whether an authorized source is known for the candidate (from wishlist searches). */
  availability: "available" | "unavailable" | "unknown" | null;
  /** Your wishlist entry for this original. */
  wishlist: WishlistEntry | null;
  earliest: RecordingRef | null;
  best_known: RecordingRef | null;
  direct_source: RecordingRef | null;
  evidence: Record<string, unknown>;
  last_searched_at: ISODateTime | null;
  updated_at: ISODateTime;
}

export interface MissingOriginalsPage {
  items: MissingOriginal[];
  total: number;
  counts: Record<MissingOriginalStatus, number>;
  limit: number;
  offset: number;
}

export type MissingOriginalAction = "wishlist" | "acquire" | "find_source" | "search" | "dismiss" | "confirm" | "reject" | "ignore" | "unignore" | "always";

export interface MissingOriginalActionResult {
  track_id: UUID;
  ok: boolean;
  status: MissingOriginalStatus | null;
  message: string | null;
}

export type AcquisitionRuleKind = "recommendations" | "followed_releases" | "genres" | "originals" | "creator_catalogs";

export interface AcquisitionRule {
  id: UUID;
  name: string;
  kind: AcquisitionRuleKind | string;
  config: { limit_per_week?: number; genres?: string[]; min_score?: number; catalogs?: string[] };
  enabled: boolean;
  last_run_at: ISODateTime | null;
  last_result: Record<string, number>;
}

export interface DiscoverySettings {
  enabled: boolean;
  refresh_hours: number;
  hidden_gem_fans: number;
  new_release_days: number;
  originals_enabled: boolean;
  originals_per_run: number;
  /** Phase 27: storage (GB) automatic acquisitions may use; 0 turns them off. */
  auto_acquire_quota_gb: number;
  /** Phase 33: original modes for people who never chose their own. */
  default_original_mode?: OriginalMode;
  default_original_overrides?: Record<string, OriginalMode>;
  /** Phase 33: automatic actions need at least this confidence (people may ask for more). */
  min_confidence_floor?: number;
  /** Phase 33: caps on each person's automatic acquisitions of originals and other versions. */
  max_auto_per_day?: number;
  max_auto_per_week?: number;
}

// --- Phase 22: module directories --------------------------------------------------------------------------------------

export interface ModuleDirectory {
  /** Phase 25: `registry` is the Sonara registry (modules, themes and templates), listed first. */
  kind: "registry" | "official" | "community";
  configured: boolean;
  url: string | null;
  name: string | null;
  verified: boolean;
  signature_required: boolean;
  fetched_at: ISODateTime | null;
  error: string | null;
  module_count: number;
  theme_count?: number;
  template_count?: number;
  skipped: { position: number; id: string | null; problems: string[] }[];
  /** Entries of a type or template kind this version of Sonara doesn't know (from a newer Sonara); left out. Older servers leave it out. */
  newer?: number;
}

export interface DirectoryRelease {
  version: string;
  manifest_url: string;
  manifest_sha256: string;
  manifest_signature: string | null;
  released_at: ISODateTime | null;
  notes: string | null;
  changelog_url: string | null;
  sonara_api_version: string;
  minimum_sonara_version: string | null;
  maximum_sonara_version: string | null;
  image: string | null;
  image_digest: string | null;
  /** Phase 26: how the release runs, when the registry says (static: interface only, no service). */
  runtime?: "container" | "remote" | "static" | null;
  problems: string[];
}

export interface SecurityReview {
  status: "reviewed" | "unreviewed" | "flagged" | string;
  reviewed_at: ISODateTime | null;
  reviewer: string | null;
  notes: string | null;
  report_url: string | null;
}

export interface DirectoryEntry {
  id: string;
  name: string;
  description: string;
  author: string;
  license: string;
  official: boolean;
  directory: "registry" | "official" | "community";
  categories: string[];
  repository: string | null;
  documentation: string | null;
  homepage: string | null;
  security_review: SecurityReview | null;
  releases: DirectoryRelease[];
  latest: string | null;
  latest_compatible: string | null;
  compatible: boolean;
  installed_version: string | null;
  installed_status: string | null;
  update_available: string | null;
}

export interface ModuleRegistry {
  configured: boolean;
  directories: ModuleDirectory[];
  modules: DirectoryEntry[];
}

// --- Phase 25: themes, templates, the Sonara registry, waveforms -------------------------------------------------------

/** The twelve color tokens of a theme mode (all `#rrggbb`). */
export interface ThemeColors {
  background: string;
  surface: string;
  surface_alt: string;
  text: string;
  text_muted: string;
  accent: string;
  accent_text: string;
  border: string;
  danger: string;
  success: string;
  warning: string;
  focus: string;
  /** Phase 26, optional: those areas' own backgrounds (fall back to background / surface). */
  sidebar?: string | null;
  player?: string | null;
  panel?: string | null;
  /** Glows and gradients. */
  glow?: string | null;
  /** The waveform-style seek bars' two tones (fall back to accent / muted). */
  waveform_played?: string | null;
  waveform_rest?: string | null;
}

export type ThemeFont = "system" | "serif" | "mono" | "rounded";

// --- Phase 26: components (which built-in variant every part uses) ------------------------------------------------

export type SeekBarStyle = "plain" | "thin" | "waveform" | "mirrored" | "dots" | "module";

export interface ThemeComponents {
  seek_bar: {
    style: SeekBarStyle;
    /** 40–160 (waveform, mirrored, dots). */
    bars: number;
    /** 0–4 px between bars. */
    gap: number;
    rounded: boolean;
    /** "<module id>:<component id>" with style "module". */
    component: string | null;
    fallback: Exclude<SeekBarStyle, "module">;
  };
  player_bar: {
    layout: "standard" | "centered" | "compact" | "floating";
    artwork: "square" | "rounded" | "circle" | "hidden";
    background: "solid" | "blur" | "transparent";
  };
  now_playing: {
    artwork: "square" | "rounded" | "circle" | "vinyl";
    chips: boolean;
    background: "none" | "artwork_blur" | "glow";
    artwork_component: string | null;
    visualizer: string | null;
    /** Phase 44: what the Visualizer begins with until the person chose something ("builtin:aurora" or a template's id). */
    visualizer_preset: string | null;
    visualizer_palette: "preset" | "artwork" | "theme" | null;
    visualizer_transition: string | null;
  };
  sidebar: { style: "solid" | "transparent" | "glass"; active: "pill" | "bar" | "tint"; icons: boolean };
  cards: {
    /** 0–48; null = the theme's radius. */
    artwork_radius: number | null;
    artists: "circle" | "rounded" | "square";
    shadow: "none" | "soft" | "glow";
    hover: "none" | "lift" | "glow" | "zoom";
    titles: "below" | "overlay";
  };
  buttons: { shape: "pill" | "rounded" | "square"; style: "solid" | "soft" | "outline" };
  track_rows: { striped: boolean; artwork: boolean; numbers: boolean; hover: "tint" | "outline" };
  headers: { style: "plain" | "gradient" | "artwork_blur" | "glow" };
  background: { style: "solid" | "gradient" | "glow" | "image"; gradient_angle: number; component: string | null };
  typography: {
    heading_font: ThemeFont | null;
    /** 0.85–1.25. */
    scale: number;
    /** null: Sonara's own weight. */
    heading_weight: 400 | 500 | 600 | 700 | 800 | null;
    letter_spacing: "tight" | "normal" | "wide";
    uppercase_labels: boolean;
  };
  effects: {
    glow: "none" | "soft" | "strong";
    blur: boolean;
    motion: "full" | "reduced" | "none";
    borders: "none" | "subtle" | "strong";
    scrollbars: "thin" | "default" | "hidden";
  };
  icons: { stroke: "thin" | "regular" | "bold" };
}

export type ThemeComponentPart = keyof ThemeComponents;

/** A partial components object: what a person changed (`preferences.appearance.overrides`). */
export type ComponentOverrides = { [P in ThemeComponentPart]?: Partial<ThemeComponents[P]> };

export type ThemeArea = "main" | "sidebar" | "player" | "panel" | "login";

export interface ThemeBackground {
  url: string;
  fit: "cover" | "top" | "tile" | "contain";
  /** 0.05–1, applies to the image only. */
  opacity: number;
}

export interface ThemeRequirement {
  id: string;
  minimum_version: string | null;
  status: "enabled" | "installed" | "outdated" | "missing";
  name: string | null;
  version: string | null;
}

export interface ThemeSuggestion {
  type: "template";
  id: string;
}

/** `GET /registry/themes/{id}/preview`: a release, downloaded and checked, not installed. */
export interface RegistryThemePreview {
  id: string;
  name: string;
  version: string;
  official: boolean;
  manifest_sha256: string;
  components: ThemeComponents;
  contrast: Partial<Record<"dark" | "light", ContrastReport>>;
  requires: {
    id: string;
    minimum_version: string | null;
    status: ThemeRequirement["status"];
    installed_version: string | null;
    in_registry: boolean;
    name: string | null;
    registry_version: string | null;
    official: boolean;
  }[];
  suggests: ThemeSuggestion[];
}

/** `POST /registry/themes/{id}/install`. */
export interface RegistryThemeInstall {
  action: "installed" | "updated";
  theme: Theme;
  /** With `with_requirements`: what happened to each required module. */
  modules?: {
    id: string;
    action: "installed" | "updated" | "already_installed" | "not_in_registry";
    status: string;
    version?: string;
    /** Permissions still waiting for review. */
    needs_review?: string[];
  }[];
}

export interface ContrastCheck {
  foreground: string;
  background: string;
  ratio: number;
  minimum: number;
  ok: boolean;
}

export interface ContrastReport {
  ok: boolean;
  checks: ContrastCheck[];
  warnings: string[];
}

export interface Theme {
  id: string;
  name: string;
  version: string;
  author: string;
  license: string;
  description: string;
  official: boolean;
  source: "registry" | "upload" | (string & {});
  enabled: boolean;
  modes: Partial<Record<"dark" | "light", ThemeColors>>;
  /** 0–24 px. */
  radius: number;
  font: ThemeFont | (string & {});
  preview_url: string | null;
  background_url: string | null;
  /** Phase 26: every part, defaults filled in (older servers leave it out). */
  components?: ThemeComponents;
  /** Phase 26: background images per area. */
  backgrounds?: Partial<Record<ThemeArea, ThemeBackground>>;
  requires?: ThemeRequirement[];
  suggests?: ThemeSuggestion[];
  contrast: Partial<Record<"dark" | "light", ContrastReport>>;
  installed_at: ISODateTime;
  updated_at: ISODateTime;
}

export interface ThemesResponse {
  items: Theme[];
  /** Your `theme_id`. */
  selected: string | null;
  /** Phase 26: Sonara's own look (every part's built-in variant). */
  defaults?: ThemeComponents;
}

export interface ThemeCheckResult {
  id: string;
  name: string;
  version: string;
  contrast: Partial<Record<"dark" | "light", ContrastReport>>;
}

export type TemplateKind = "layout" | "smart_playlist" | "widget" | "organization" | "inbox_rules";

export interface RegistryTheme extends Omit<DirectoryEntry, "directory"> {
  directory: string;
}

export interface RegistryTemplate extends Omit<DirectoryEntry, "directory"> {
  directory: string;
  kind: TemplateKind | (string & {});
}

/** `GET /registry`: themes and templates from the Sonara registry. */
export interface RegistryCatalog {
  configured: boolean;
  server_version: string;
  themes: RegistryTheme[];
  templates: RegistryTemplate[];
}

/** `GET /registry/templates/{id}`: the template release and whether you may apply it. */
export interface TemplateDetail {
  id: string;
  kind: TemplateKind | (string & {});
  name: string;
  version: string;
  author: string;
  license: string;
  description: string;
  content: Record<string, unknown>;
  official: boolean;
  can_apply: boolean;
  manifest_sha256: string;
}

export interface TemplateApplyResult {
  kind: TemplateKind | (string & {});
  name?: string;
  layout_id?: string;
  playlist_id?: string;
  widget_id?: string;
  organization_template?: string;
  added?: number;
  /** Phase 43: `insights_dashboard`, `insights_report`, `insights_card`. */
  dashboard_id?: string;
  report_id?: string;
  design_id?: string;
  review?: Record<string, unknown>;
  /** Phase 44: `visualizer_preset`. `lost`: changes of yours that no longer fit the installed version, as paths. */
  preset_id?: string;
  preset_ref?: string;
  lost?: string[];
}

/**
 * `GET /tracks/{id}/waveform`: 160 loudness bars (0–255) of the first `covers_ms` of the song: less than `duration_ms`
 * when it's longer than the server analyzes. Before Sonara 1.16 `covers_ms` is missing and `duration_ms` was that length.
 */
export interface Waveform {
  bars: number[];
  count: number;
  duration_ms: number | null;
  covers_ms?: number | null;
}

// ---------------------------------------------------------------------------
// Phase 39: Subsonic apps (the OpenSubsonic API at /rest; API.md "Managing app passwords and API keys")

/** `password`: an app password (with the username, in every Subsonic app); `api_key`: a Subsonic API key (`apiKey`, newer OpenSubsonic apps). */
export type SubsonicCredentialKind = "password" | "api_key";

/** An app password or Subsonic API key, never its secret. */
export interface SubsonicCredential {
  id: UUID;
  kind: SubsonicCredentialKind;
  name: string;
  /** The secret's last 4 characters. */
  hint: string;
  created_at: ISODateTime;
  last_used_at: ISODateTime | null;
  /** The app's name (its `c` parameter) when it was last used. */
  last_client: string | null;
  revoked_at: ISODateTime | null;
}

/** `GET /me/subsonic` (subsonic.use; not for demo guests or API keys). */
export interface MeSubsonic {
  /** Subsonic apps are turned on on this server (settings group `subsonic`). */
  enabled: boolean;
  /** The older token sign-in (`t` and `s`) is accepted. */
  token_auth: boolean;
  username: string;
  /** SONARA_PUBLIC_URL, or null: use the website's own address. */
  server_url: string | null;
  /** Newest first, revoked ones included until deleted. */
  credentials: SubsonicCredential[];
}

/** `POST /me/subsonic/credentials` → 201: the secret is in this answer only. */
export interface SubsonicCredentialCreated {
  credential: SubsonicCredential;
  secret: string;
}

/** `GET /subsonic/credentials` (users.manage): everyone's, with their owners. */
export interface SubsonicAdminCredential extends SubsonicCredential {
  user_id: UUID;
  username: string;
  display_name: string;
  last_ip: string | null;
}

/** Settings group `subsonic` (system.manage). */
export interface SubsonicSettings {
  /** Answer the OpenSubsonic API at /rest; credentials are kept while it's off. */
  enabled: boolean;
  /** Accept the token sign-in (md5 of the app password and a salt), which older apps need. */
  token_auth: boolean;
}
