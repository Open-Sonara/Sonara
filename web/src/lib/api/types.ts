/**
 * Types for the Phase 1 API contract (docs/API.md). Field names match the
 * JSON wire format exactly.
 */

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
] as const;

export type Permission = (typeof PERMISSIONS)[number];

export type RoleCode = "admin" | "library_manager" | "user" | "restricted";

export interface Role {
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
  created_at: ISODateTime;
  last_login_at: ISODateTime | null;
}

export type ThemeMode = "dark" | "light" | "system";
export type StreamingQuality = "original" | "high" | "standard" | "data_saver" | "custom";

export interface Preferences {
  theme: ThemeMode;
  accent_color: string | null;
  streaming_quality: StreamingQuality;
  custom_bitrate_kbps: number | null;
  preferences: Record<string, unknown>;
}

export interface SessionInfo {
  id: UUID;
  expires_at: ISODateTime;
}

export interface SessionResponse {
  user: User;
  preferences: Preferences;
  csrf_token: string;
  session: SessionInfo;
  token: string | null;
}

export type MeResponse = Omit<SessionResponse, "token">;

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
  current_password: string;
  new_password: string;
}

export interface UpdateMeRequest {
  display_name?: string;
  email?: string | null;
  history_enabled?: boolean;
}

export interface InviteCheck {
  valid: boolean;
  role: string | null;
  email: string | null;
  expires_at: ISODateTime | null;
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
  transcoding: {
    enabled: boolean;
    codec: TranscodeCodec;
    high_kbps: number;
    standard_kbps: number;
    data_saver_kbps: number;
  };
  storage_limit_gb: number | null;
}

export interface LibrarySettings {
  organization_template: string;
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
