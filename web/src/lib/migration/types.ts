/**
 * Sonara Migration (Phase 38): the shapes the Migration center reads, matching the server (`services/migrate/views.py`,
 * `adapters/base.py`, `adapters/registry.py`, the `out()` functions of `sources.py`, `plans.py` and `uploads.py`).
 * Builders add their own shapes in their own files (`lib/migration/<area>.ts`); shared vocabularies live here once.
 * Not desktop-synced; no `next/*` imports.
 */
import type { UUID } from "@/lib/api/types";

/** Data categories in the order they run (server `categories.CATEGORIES`). */
export const MIGRATION_CATEGORIES = [
  "users",
  "media",
  "storage",
  "library",
  "metadata",
  "artwork",
  "tags",
  "playlists",
  "smart_playlists",
  "favorites",
  "ratings",
  "follows",
  "play_counts",
  "history",
  "wishlist",
  "collections",
  "monitoring",
  "quality_profiles",
  "automation",
  "lyrics",
  "music_videos",
  "preferences",
  "settings",
] as const;
export type MigrationCategory = (typeof MIGRATION_CATEGORIES)[number];

export const CATEGORY_LABELS: Record<MigrationCategory, string> = {
  users: "Accounts",
  media: "Audio files",
  storage: "Storage references",
  library: "Recordings, artists and albums",
  metadata: "Metadata and genres",
  artwork: "Artwork",
  tags: "Custom tags",
  playlists: "Playlists",
  smart_playlists: "Smart playlists",
  favorites: "Favorites",
  ratings: "Ratings",
  follows: "Followed artists",
  play_counts: "Play counts",
  history: "Listening history",
  wishlist: "Wishlist",
  collections: "Collections",
  monitoring: "Monitored artists and releases",
  quality_profiles: "Quality preferences",
  automation: "Automations",
  lyrics: "Lyrics",
  music_videos: "Music videos",
  preferences: "User preferences",
  settings: "Application settings",
};

/** Categories a person with `migration.use` may import into their own account (server `PERSONAL_CATEGORIES`). */
export const PERSONAL_CATEGORIES: readonly MigrationCategory[] = ["playlists", "smart_playlists", "favorites", "ratings", "follows", "play_counts", "history", "wishlist", "collections", "monitoring", "preferences"];

/** Capability levels (§54.7): the first three can be declared; the rest come from a live check of the source. */
export const SUPPORT_LEVELS = ["full", "partial", "unsupported", "needs_permission", "needs_export", "needs_setup", "unknown"] as const;
export type SupportLevel = (typeof SUPPORT_LEVELS)[number];

export const SUPPORT_LABELS: Record<SupportLevel, string> = {
  full: "Supported",
  partial: "Partly supported",
  unsupported: "Not supported",
  needs_permission: "Needs permission",
  needs_export: "Needs an export file",
  needs_setup: "Needs setup",
  unknown: "Not checked yet",
};

export const CAPABILITY_AREAS = ["libraries", "users", "media_files", "playlists", "favorites", "history", "ratings", "collections", "monitoring", "incremental", "export_limits", "required_permissions"] as const;
export type CapabilityArea = (typeof CAPABILITY_AREAS)[number];

export interface SupportLine {
  level: SupportLevel;
  /** Plain text; present unless the level is `full`. */
  reason: string | null;
  incremental: boolean;
}

export interface CapabilityReport {
  adapter: string;
  version: string | null;
  checked_at: string;
  categories: Partial<Record<MigrationCategory, SupportLine>>;
  areas: Partial<Record<CapabilityArea, SupportLine>>;
  notes: string[];
  report_version: number;
}

export type SourceScope = "personal" | "server";

/** A source type (`GET /migration/providers`): built in, from a module, or one Sonara can't read (with the reason). */
export interface ProviderInfo {
  id: string;
  name: string;
  scopes: SourceScope[];
  /** False: not built yet on this server, or a platform Sonara can't read (`reason`, maybe an `alternative`). */
  available: boolean;
  reason: string | null;
  alternative: string | null;
  /** Whether you may connect it (personal sources: `migration.use`; server sources: `migration.manage`). */
  allowed: boolean;
  auth_methods: string[];
  supported_versions: string | null;
  categories: Partial<Record<MigrationCategory, SupportLine>>;
  export_formats: string[];
  media: string;
  rate_limit: string | null;
  limitations: string[];
  requirements: string[];
  module_id: string | null;
  config_schema: Record<string, unknown> | null;
}

export const UPLOAD_STATES = ["uploading", "ready", "expired", "deleted"] as const;
export type UploadState = (typeof UPLOAD_STATES)[number];

export interface UploadView {
  id: UUID;
  /** For display only. */
  filename: string;
  size_bytes: number | null;
  sha256: string | null;
  detected_kind: string;
  state: UploadState;
  created_at: string;
  expires_at: string | null;
}

export type CredentialKind = "api_key" | "token" | "password" | "oauth_ref";
export type CredentialRemoval = "never" | "completion" | "timestamp";

/** What the API says about a source's credential: never the value. */
export interface CredentialHint {
  kind: CredentialKind;
  /** The last four characters of a long secret, or null. */
  key_hint: string | null;
  remove_after: CredentialRemoval;
  expires_at: string | null;
  has_ca: boolean;
  has_extra: boolean;
  created_at: string;
  updated_at: string;
  last_used_at: string | null;
}

export type SourceState = "active" | "error" | "disconnected";

export interface SourceView {
  id: UUID;
  adapter: string;
  name: string;
  owner_id: UUID;
  scope: SourceScope;
  base_url: string | null;
  account_ref: string | null;
  installation_id: string | null;
  detected_version: string | null;
  provider_account_id: UUID | null;
  storage_location_id: UUID | null;
  library_root_id: UUID | null;
  upload_ids: UUID[];
  settings: Record<string, unknown>;
  capabilities: CapabilityReport | null;
  capabilities_checked_at: string | null;
  state: SourceState;
  last_error: string | null;
  last_tested_at: string | null;
  created_at: string;
  updated_at: string;
  disconnected_at: string | null;
  credential: CredentialHint | null;
  /** A server source that can only be read with a credential has none (deleted when its migration finished, or a Plex
   * sign-in that never completed): give it a new one before it's synchronized. */
  credential_missing?: boolean;
}

/** The credential sent once when connecting (stored encrypted; never shown again). */
export interface CredentialInput {
  kind: CredentialKind;
  secret?: string;
  extra?: Record<string, string>;
  ca_pem?: string;
  remove_after?: CredentialRemoval;
  expires_at?: string;
}

export interface SourceInput {
  adapter: string;
  name?: string;
  scope?: SourceScope;
  base_url?: string;
  account_ref?: string;
  settings?: Record<string, unknown>;
  upload_ids?: UUID[];
  provider_account_id?: UUID;
  storage_location_id?: UUID;
  library_root_id?: UUID;
  credential?: CredentialInput;
}

/** What `PATCH /migration/sources/{id}` changes: a credential sent here replaces the stored one (and reconnects a
 * disconnected source); `account_ref` can change only until a migration from the source was approved. */
export interface SourcePatch {
  name?: string;
  base_url?: string;
  account_ref?: string;
  settings?: Record<string, unknown>;
  upload_ids?: UUID[];
  storage_location_id?: UUID;
  library_root_id?: UUID;
  credential?: CredentialInput;
}

export interface ConnectionResult {
  ok: boolean;
  detail: string | null;
  version: string | null;
  installation_id: string | null;
  account_ref: string | null;
}

export type PathStyle = "posix" | "windows" | "unc" | "s3";
export type UnicodeForm = "none" | "nfc" | "nfd";

export interface PathMapping {
  id: UUID;
  position: number;
  source_prefix: string;
  style: PathStyle;
  case_insensitive: boolean;
  unicode_form: UnicodeForm;
  library_root_id: UUID;
  dest_prefix: string;
}

export const MEDIA_MODES = ["zero_copy", "read_only", "copy", "move", "metadata_only", "reference_only", "cloud"] as const;
export type MediaMode = (typeof MEDIA_MODES)[number];
export const PLAYLIST_CONFLICTS = ["separate", "merge", "append", "replace", "skip", "ask"] as const;
export type PlaylistConflict = (typeof PLAYLIST_CONFLICTS)[number];
export const AUTOMATION_POLICIES = ["suppress", "defer", "allow_selected", "allow_all"] as const;
export type AutomationPolicyMode = (typeof AUTOMATION_POLICIES)[number];
export const USER_MAPPING_ACTIONS = ["existing", "create", "historical", "exclude"] as const;
export type UserMappingAction = (typeof USER_MAPPING_ACTIONS)[number];
export const WIZARD_STEPS = ["source", "connection", "discovery", "categories", "users", "libraries", "matching", "preview", "warnings", "confirm", "progress", "results", "review", "sync"] as const;
export type WizardStep = (typeof WIZARD_STEPS)[number];

export interface CategoryChoice {
  enabled: boolean;
  media_mode?: MediaMode;
  conflict?: PlaylistConflict;
  /** The category's own options (its builder documents them in contracts.md). */
  options: Record<string, unknown>;
}

export interface AutomationPolicy {
  mode: AutomationPolicyMode;
  workflow_ids?: UUID[];
  approved?: boolean;
}

export interface UserMapping {
  source_user_id: string;
  source_user_name: string | null;
  action: UserMappingAction;
  user_id: UUID | null;
  invite_id: UUID | null;
  confirmed_at: string | null;
}

export type PlanState = "draft" | "ready" | "archived";

export interface PlanView {
  id: UUID;
  owner_id: UUID;
  source_id: UUID | null;
  name: string;
  mode: "simple" | "advanced";
  wizard_step: WizardStep | null;
  categories: Partial<Record<MigrationCategory, CategoryChoice>>;
  media_mode: MediaMode | null;
  matching: Record<string, unknown>;
  metadata_policy: Record<string, unknown>;
  playlist_conflict: PlaylistConflict;
  automation_policy: AutomationPolicy;
  sync: Record<string, unknown>;
  state: PlanState;
  template_ref: string | null;
  cutover_at: string | null;
  created_at: string;
  updated_at: string;
  user_mappings: UserMapping[];
}

export interface PlanInput {
  source_id: UUID;
  name?: string;
  mode?: "simple" | "advanced";
  categories?: Partial<Record<MigrationCategory, Partial<CategoryChoice>>>;
  media_mode?: MediaMode | null;
  matching?: Record<string, unknown>;
  metadata_policy?: Record<string, unknown>;
  playlist_conflict?: PlaylistConflict;
  automation_policy?: AutomationPolicy;
  sync?: Record<string, unknown>;
  wizard_step?: WizardStep;
}

export const JOB_KINDS = ["import", "sync", "rollback", "export_bundle"] as const;
export type JobKind = (typeof JOB_KINDS)[number];
export const JOB_STATES = ["queued", "running", "pausing", "paused", "waiting", "ready", "completed", "completed_with_errors", "failed", "cancelling", "cancelled", "rolling_back", "rolled_back"] as const;
export type JobState = (typeof JOB_STATES)[number];
/** States of a job that isn't finished (one active job per source and kind). */
export const JOB_ACTIVE: readonly JobState[] = ["queued", "running", "pausing", "paused", "waiting", "ready", "cancelling", "rolling_back"];
export const JOB_WAITING_FOR = ["approval", "storage", "window", "budget", "quota", "source", "review", "resources"] as const;
export type JobWaitingFor = (typeof JOB_WAITING_FOR)[number];
export const JOB_STEPS = ["validate", "discover", "preview", "apply", "media", "verify", "finalize"] as const;
export type JobStep = (typeof JOB_STEPS)[number];
export const STAGES = ["fetch", "match", "apply", "media", "verify"] as const;
export type StageName = (typeof STAGES)[number];
export type StageState = "pending" | "running" | "completed" | "completed_with_errors" | "failed" | "skipped" | "cancelled";
export const STAGE_COUNTERS = ["discovered", "imported", "matched", "merged", "skipped", "rejected", "review", "failed", "duplicates_prevented", "bytes"] as const;
export type StageCounter = (typeof STAGE_COUNTERS)[number];

export const JOB_STATE_LABELS: Record<JobState, string> = {
  queued: "Queued",
  running: "Running",
  pausing: "Pausing",
  paused: "Paused",
  waiting: "Waiting",
  ready: "Ready for approval",
  completed: "Completed",
  completed_with_errors: "Completed with problems",
  failed: "Failed",
  cancelling: "Cancelling",
  cancelled: "Cancelled",
  rolling_back: "Rolling back",
  rolled_back: "Rolled back",
};

export interface StageView {
  category: MigrationCategory;
  stage: StageName;
  position: number;
  state: StageState;
  counters: Partial<Record<StageCounter, number>>;
  /** How many item failures the stage keeps. */
  failures: number;
  error: string | null;
  started_at: string | null;
  finished_at: string | null;
}

export interface JobView {
  id: UUID;
  kind: JobKind;
  state: JobState;
  step: JobStep | null;
  waiting_for: JobWaitingFor | null;
  plan_id: UUID | null;
  source_id: UUID | null;
  owner_id: UUID | null;
  /** The stage counters summed, plus `suppressed`/`deferred` tallies of held-back events per type. */
  counters: Partial<Record<StageCounter, number>> & { suppressed?: Record<string, number>; deferred?: Record<string, number> };
  preview_at: string | null;
  preview_expires_at: string | null;
  approved_at: string | null;
  approved_by_id: UUID | null;
  started_at: string | null;
  finished_at: string | null;
  created_at: string;
  error: string | null;
  automation_policy: AutomationPolicy | Record<string, never>;
  open_reviews: number;
  rollback_of_id: UUID | null;
  followup_reviewed_at: string | null;
  stages: StageView[];
  /**
   * Sonara Vault (Phase 40): `GET /migrate/jobs/{id}` only. The recovery points to compare before and after an import
   * (`null` without `vault.use` and for runs that don't import; absent from lists).
   */
  vault_comparison?: VaultComparison | null;
}

/** `ready`; `running` (the run hasn't finished); `needs_point` (no point since it finished); `no_point_before`. */
export interface VaultComparison {
  state: "ready" | "running" | "needs_point" | "no_point_before";
  from_point_id: UUID | null;
  from_created_at: string | null;
  /** True when the point was made for this import (its protected operation); false when the newest earlier one stands in. */
  from_migration_point: boolean;
  to_point_id: UUID | null;
  to_created_at: string | null;
}

export interface CategoryEstimate {
  category: MigrationCategory;
  records: number | null;
  matched: number | null;
  unmatched: number | null;
  duplicates: number | null;
  conflicts: number | null;
  unsupported: number | null;
  review: number | null;
  bytes: number | null;
  destructive: Record<string, unknown>[];
  warnings: string[];
  /** Why the category can't run (not offered by the source, or not built yet on this server). */
  unavailable: string | null;
  details: Record<string, unknown>;
  level: SupportLevel;
}

export interface PreviewSection {
  key: string;
  title: string;
  counts: Record<string, number | null>;
  lines: string[];
  items: Record<string, unknown>[];
}

/** The preview document (§54.12) a person approves. */
export interface PreviewDocument {
  version: number;
  generated_at: string;
  expires_at: string;
  source: { id: UUID; adapter: string; name: string; installation_id: string | null; version: string | null };
  capabilities: CapabilityReport;
  categories: Partial<Record<MigrationCategory, CategoryEstimate>>;
  unsupported: { category: MigrationCategory; label: string; level: SupportLevel; reason: string }[];
  destructive: (Record<string, unknown> & { category: MigrationCategory })[];
  warnings: { category: MigrationCategory; text: string }[];
  totals: Record<string, number>;
  users: { source_user_id: string; user_id: UUID | null }[];
  sections: PreviewSection[];
  config_fingerprint: string;
}

/** `GET /migration/jobs/{id}/preview`: approval quotes `fingerprint` back. */
export interface JobPreview {
  job_id: UUID;
  fingerprint: string;
  expires_at: string;
  preview: PreviewDocument;
}

export interface ApproveInput {
  preview_fingerprint: string;
  confirm_destructive?: boolean;
  automation_policy?: AutomationPolicy;
  /** False: approved but paused until started. */
  start?: boolean;
}

export const REVIEW_KINDS = [
  "unmatched_recording",
  "ambiguous_artist",
  "conflicting_edition",
  "incorrect_version",
  "metadata_conflict",
  "duplicate_candidate",
  "unsupported_smart_rule",
  "user_mapping_conflict",
  "unresolved_path",
  "unavailable_file",
  "ambiguous_listen",
  "unsupported_quality_rule",
  "unsupported_monitoring_rule",
  "over_limit",
  "playlist_conflict",
  "rollback_conflict",
] as const;
export type ReviewKind = (typeof REVIEW_KINDS)[number];
export const REVIEW_ACTIONS = ["confirm", "reject", "choose", "search", "keep_separate", "skip", "defer", "create_wishlist", "correct_mapping", "retry", "dismiss"] as const;
export type ReviewAction = (typeof REVIEW_ACTIONS)[number];
export type ReviewState = "open" | "resolved" | "deferred" | "dismissed";

export interface ReviewItemView {
  id: UUID;
  kind: ReviewKind;
  category: MigrationCategory | null;
  state: ReviewState;
  source_key: string;
  source_id: UUID;
  job_id: UUID | null;
  owner_id: UUID;
  mapping_id: UUID | null;
  payload: Record<string, unknown>;
  /** What can be done with this item (bulk resolution offers the actions every selected item has). */
  actions: ReviewAction[];
  resolution: string | null;
  created_at: string;
  resolved_at: string | null;
}

export type ExportScope = "personal" | "server";
export type ExportFormat = "json" | "csv" | "m3u8" | "xspf" | "bundle";

export interface Page<T> {
  items: T[];
  next_cursor?: string | null;
}

/** Real-time events on the `migration` channel (session-only; server `services/migrate/events.py` REALTIME). */
export const MIGRATION_REALTIME_EVENTS = ["migration.progress", "migration.job_updated", "migration.stage_updated", "migration.review_changed", "migration.upload_ready", "migration.source_updated"] as const;
export type MigrationRealtimeEvent = (typeof MIGRATION_REALTIME_EVENTS)[number];
