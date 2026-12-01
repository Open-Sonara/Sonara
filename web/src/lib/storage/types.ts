/**
 * Sonara Storage (Phase 31): the shapes of the `/api/v1/storage` API and the storage parts of other APIs.
 * Shared by every storage screen; the server matches these (docs/API.md, "Storage").
 */
import type { ISODateTime, UUID } from "@/lib/api/types";

export type StorageKind = "local" | "s3" | "module";
export type S3Flavor = "aws" | "r2" | "b2" | "wasabi" | "minio" | "garage" | "gcs" | "generic";
export type LocalFlavor = "disk" | "smb" | "nfs";
export type AddressingStyle = "auto" | "path" | "virtual";
export type LocationPurpose = "library" | "general";
export type LocationMode = "read_write" | "read_only";
export type StorageTier = "hot" | "warm" | "cold" | "archive";
export type StreamingMode = "proxied" | "direct" | "auto";
export type CachePreference = "default" | "always" | "never";
export type HealthStatus = "unknown" | "healthy" | "degraded" | "unavailable";
export type Availability = "available" | "cached" | "unavailable" | "archived" | "missing";

export type StorageCapability =
  | "list" | "head" | "read" | "range_read" | "write" | "multipart_upload" | "server_side_copy" | "delete"
  | "checksum_sha256" | "content_md5" | "presigned_urls" | "cors_config" | "versioning" | "storage_classes"
  | "archive_restore" | "usage_report" | "event_notifications" | "conditional_write";

/** Content types that routing rules and locations accept (contract §10). */
export type StorageContentType =
  | "audio" | "lossless" | "archived" | "video" | "album_artwork" | "artist_artwork" | "backups" | "lyrics"
  | "analysis" | "waveform" | "acquisition_temp" | "transcode_cache" | "module_assets";

export interface FlavorField {
  key: string;
  label: string;
  type: "string" | "secret" | "number" | "boolean" | "select";
  required: boolean;
  placeholder?: string | null;
  help?: string | null;
  options?: { value: string; label: string }[] | null;
}

export interface StorageClassInfo {
  name: string;
  label: string;
  needs_restore: boolean;
  minimum_days: number | null;
}

export interface Flavor {
  kind: StorageKind;
  flavor: string;
  label: string;
  description: string;
  fields: FlavorField[];
  defaults: { endpoint_url: string | null; region: string | null; addressing_style: AddressingStyle | null };
  capabilities: StorageCapability[];
  storage_classes: StorageClassInfo[];
  notes: string[];
  module: { id: UUID; name: string } | null;
}

export interface Credential {
  id: UUID;
  label: string;
  kind: "static" | "env" | "file" | "none" | "module";
  state: "pending" | "active" | "retired";
  key_hint: string | null;
  reference: { access_key_env?: string; secret_env?: string; access_key_file?: string; secret_file?: string };
  created_at: ISODateTime;
  activated_at: ISODateTime | null;
  last_used_at: ISODateTime | null;
}

export type CredentialIn =
  | { kind: "static"; access_key_id: string; secret_access_key: string; session_token?: string | null; label?: string }
  | { kind: "env"; access_key_env: string; secret_env: string; label?: string }
  | { kind: "file"; access_key_file: string; secret_file: string; label?: string }
  | { kind: "none"; label?: string }
  | { kind: "module"; values: Record<string, unknown>; label?: string };

export interface Provider {
  id: UUID;
  name: string;
  kind: StorageKind;
  flavor: string;
  builtin: boolean;
  endpoint_url: string | null;
  region: string | null;
  addressing_style: AddressingStyle;
  allow_private_network: boolean;
  has_ca_certificate: boolean;
  connect_timeout_s: number;
  read_timeout_s: number;
  max_attempts: number;
  options: Record<string, unknown>;
  credential: Credential | null;
  credentials: Credential[];
  locations: number;
  last_test_at: ISODateTime | null;
  last_test_ok: boolean | null;
  created_at: ISODateTime;
}

export interface ProviderIn {
  name: string;
  kind: StorageKind;
  flavor: string;
  endpoint_url?: string | null;
  region?: string | null;
  addressing_style?: AddressingStyle;
  allow_private_network?: boolean;
  /** PEM text; send null to remove. */
  ca_certificate?: string | null;
  connect_timeout_s?: number;
  read_timeout_s?: number;
  max_attempts?: number;
  options?: Record<string, unknown>;
  credential?: CredentialIn;
}

export interface Pricing {
  currency?: string;
  per_gb_month?: number | null;
  per_gb_egress?: number | null;
  per_gb_ingress?: number | null;
  per_1k_class_a?: number | null;
  per_1k_class_b?: number | null;
  minimum_storage_days?: number | null;
}

export interface Thresholds {
  monthly_cost_warning?: number | null;
  daily_egress_gb_limit?: number | null;
  restrict_background?: boolean;
}

export interface LocationHealth {
  status: HealthStatus;
  checked_at: ISODateTime | null;
  error: string | null;
  unavailable_since: ISODateTime | null;
}

export interface StorageLocation {
  id: UUID;
  name: string;
  purpose: LocationPurpose;
  provider: { id: UUID; name: string; kind: StorageKind; flavor: string };
  bucket: string | null;
  prefix: string;
  base_path: string | null;
  mode: LocationMode;
  enabled: boolean;
  quota_bytes: number | null;
  priority: number;
  tier: StorageTier;
  media_types: StorageContentType[];
  storage_class: string | null;
  streaming_mode: StreamingMode;
  url_expiry_s: number;
  max_concurrency: number;
  requests_per_second: number | null;
  cache_policy: CachePreference;
  fetch_for_analysis: boolean;
  pricing: Pricing;
  thresholds: Thresholds;
  background_restricted: boolean;
  restricted_reason: string | null;
  health: LocationHealth;
  capabilities: Partial<Record<StorageCapability, boolean>>;
  used_bytes: number | null;
  object_count: number | null;
  usage_checked_at: ISODateTime | null;
  library_root: { id: UUID; name: string } | null;
  events: { enabled: boolean; configured: boolean };
  last_test_at: ISODateTime | null;
  last_test_ok: boolean | null;
  created_at: ISODateTime;
}

export interface LocationIn {
  provider_id: UUID;
  name: string;
  purpose?: LocationPurpose;
  bucket?: string | null;
  prefix?: string;
  base_path?: string | null;
  mode?: LocationMode;
  quota_bytes?: number | null;
  priority?: number;
  tier?: StorageTier;
  media_types?: StorageContentType[];
  storage_class?: string | null;
  streaming_mode?: StreamingMode;
  url_expiry_s?: number;
  max_concurrency?: number;
  requests_per_second?: number | null;
  cache_policy?: CachePreference;
  fetch_for_analysis?: boolean;
  pricing?: Pricing;
  thresholds?: Thresholds;
}

export interface TestStep {
  key: string;
  label: string;
  ok: boolean;
  skipped: boolean;
  detail: string | null;
  duration_ms: number | null;
}

export interface TestReport {
  ok: boolean;
  latency_ms: number | null;
  steps: TestStep[];
  capabilities: Partial<Record<StorageCapability, boolean>>;
  problems: string[];
  warnings: string[];
}

export interface HealthRecord {
  checked_at: ISODateTime;
  ok: boolean;
  latency_ms: number | null;
  error_kind: string | null;
  message: string | null;
}

export interface BrowsePage {
  prefixes: string[];
  objects: { key: string; size: number; last_modified: ISODateTime }[];
  cursor: string | null;
}

/** Root responses gain this (GET /library/roots). */
export interface RootStorage {
  location_id: UUID;
  kind: StorageKind;
  flavor: string;
  location_name: string;
  health_status: HealthStatus;
  remote: boolean;
}

// --- track storage ------------------------------------------------------------------------------------------------

export type CopyRole = "primary" | "secondary" | "backup" | "replica" | "archive" | "cache";
export type CopyState = "copying" | "present" | "missing" | "archived" | "restoring" | "failed" | "deleted";

export interface CopyOut {
  /** null for the primary copy (it isn't a media_asset_locations row). */
  id: UUID | null;
  location: { id: UUID; name: string; tier: StorageTier; kind: StorageKind };
  key: string;
  role: CopyRole;
  state: CopyState;
  size_bytes: number | null;
  verified_at: ISODateTime | null;
  verify_ok: boolean | null;
  preferred: boolean;
  archived: boolean;
  restore: { in_progress: boolean; expires_at: ISODateTime | null } | null;
}

export interface TrackStorage {
  availability: Availability;
  primary: CopyOut;
  copies: CopyOut[];
  cache: { state: CacheEntryState; pinned: boolean; size_bytes: number | null; last_access_at: ISODateTime | null } | null;
}

// --- cache --------------------------------------------------------------------------------------------------------

export type CacheEntryState = "downloading" | "ready" | "failed";
export type CachePolicyKind = "frequent" | "favorites" | "playlist" | "artist" | "album" | "recent";

export interface CacheSummary {
  enabled: boolean;
  used_bytes: number;
  max_bytes: number;
  free_bytes: number | null;
  entries: number;
  pinned: number;
  downloading: number;
  hit_ratio_7d: number | null;
}

export interface CacheEntry {
  id: UUID;
  asset_type: string;
  asset_id: UUID;
  track: { id: UUID; title: string; artists: string[]; album: string | null } | null;
  size_bytes: number | null;
  state: CacheEntryState;
  pinned: boolean;
  reason: string | null;
  hits: number;
  last_access_at: ISODateTime | null;
  created_at: ISODateTime;
  expires_at: ISODateTime | null;
}

export interface CachePolicy {
  id: UUID;
  kind: CachePolicyKind;
  enabled: boolean;
  target: { id: UUID; name: string; type: "playlist" | "artist" | "album" } | null;
  params: Record<string, unknown>;
  location: { id: UUID; name: string } | null;
  priority: number;
  created_at: ISODateTime;
}

export interface CachePolicyIn {
  kind: CachePolicyKind;
  enabled?: boolean;
  target_id?: UUID | null;
  params?: Record<string, unknown>;
  location_id?: UUID | null;
  priority?: number;
}

/** Settings group `storage_cache` (GET/PUT /settings/storage_cache). */
export interface StorageCacheSettings {
  enabled: boolean;
  max_size_gb: number;
  min_free_gb: number;
  expiration_days: number;
  eviction: "lru" | "lfu";
  cache_on_play: boolean;
  prefetch: boolean;
  prefetch_interval_minutes: number;
  max_concurrent_downloads: number;
  auto_cleanup: boolean;
  max_item_mb: number;
}

/** Phase 34: kinds of background transfer the background transfer manager limits. */
export type TransferKind = "replication" | "migration" | "scanning" | "metadata" | "fingerprinting" | "analysis" | "backups" | "cache_warming";

/** What a kind honours: a bandwidth limit, jobs at once, a transfer window, waiting while remote streams are active. */
export type TransferOption = "mbps" | "max_jobs" | "window" | "pause_streams";

export interface TransferLimits {
  mbps: number | null;
  max_jobs: number | null;
  /** HH:MM in the settings' time zone; both or neither. */
  window_start: string | null;
  window_end: string | null;
  pause_during_remote_streams: boolean;
}

/** Settings group `storage_background` (GET/PUT /settings/storage_background). Off by default. */
export interface StorageBackgroundSettings {
  enabled: boolean;
  timezone: string;
  total_mbps: number | null;
  kinds: Partial<Record<TransferKind, TransferLimits>>;
}

/** GET /storage/background. */
export interface BackgroundStatus {
  enabled: boolean;
  timezone: string;
  total_mbps: number | null;
  kinds: { kind: TransferKind; label: string; options: TransferOption[]; limits: TransferLimits; blocked: string | null; in_window: boolean }[];
  pauses: { kind: TransferKind | "all"; until: string | null; reason: string; at: string | null }[];
  /** Streams from outside the home network now; null when the server has no active streams registry. */
  remote_streams: number | null;
  waiting_jobs: number;
  next_billing_period: string;
}

/** Settings group `storage` (GET/PUT /settings/storage). */
export interface StorageSettings {
  allow_private_endpoints: boolean;
  default_url_expiry_s: number;
  health_check_interval_s: number;
  failure_threshold: number;
  circuit_base_s: number;
  circuit_max_s: number;
  staging_max_gb: number;
  background_fetch_daily_gb: number;
  default_scan_rps: number;
  integrity_daily_sample: number;
  verify_by_readback: boolean;
  remote_backups_include_secret_key: boolean;
}

export interface MediaPin {
  track_ids?: UUID[];
  album_id?: UUID;
  artist_id?: UUID;
  playlist_id?: UUID;
}

// --- routing, jobs, integrity -------------------------------------------------------------------------------------

export type ConditionNode =
  | { all: ConditionNode[] }
  | { any: ConditionNode[] }
  | { not: ConditionNode }
  | { field: string; op: string; value: unknown };

export interface RuleField {
  id: string;
  label: string;
  type: "text" | "number" | "bytes" | "boolean" | "date" | "enum";
  ops: string[];
  options?: { value: string; label: string }[];
}

export type RuleAction = "place" | "replicate" | "migrate";
export type RuleSchedule = "on_import" | "hourly" | "daily" | "weekly";
export type ReplicaRole = "secondary" | "backup" | "replica";

export interface RoutingRule {
  id: UUID;
  name: string;
  enabled: boolean;
  priority: number;
  action: RuleAction;
  content_type: StorageContentType;
  conditions: ConditionNode | null;
  location: { id: UUID; name: string; tier: StorageTier };
  role: ReplicaRole | null;
  schedule: RuleSchedule | null;
  options: { delete_source?: boolean; verify?: "checksum" | "size" };
  last_run_at: ISODateTime | null;
  created_at: ISODateTime;
}

export interface RoutingRuleIn {
  name: string;
  enabled?: boolean;
  priority?: number;
  action: RuleAction;
  content_type: StorageContentType;
  conditions?: ConditionNode | null;
  location_id: UUID;
  role?: ReplicaRole | null;
  schedule?: RuleSchedule | null;
  options?: { delete_source?: boolean; verify?: "checksum" | "size" };
}

export interface RulePreview {
  matches: number;
  bytes: number;
  /** For video rules `track` is the video file; `from.id` is null for the videos folder. */
  sample: { track: { id: UUID; title: string; artists: string[] }; from: { id: UUID | null; name: string } }[];
}

export type SelectionKind = "tracks" | "albums" | "artists" | "playlists" | "library_roots" | "locations" | "all";

export type SelectionMedia = "audio" | "video";

export interface Selection {
  kind: SelectionKind;
  ids?: UUID[];
  filters?: ConditionNode | null;
  all_files?: boolean;
  /** Phase 34: audio (the default), music videos or both. */
  media?: SelectionMedia[];
  /** Phase 34, replication: the stored streaming variants of the selected files too. */
  variants?: boolean;
}

/** Phase 34: a job's estimated cost from the destination's prices (always an estimate). */
export interface JobCostEstimate {
  currency: string | null;
  upload: number;
  download: number;
  requests: number;
  requests_class_a: number;
  requests_class_b: number;
  one_time: number;
  storage_per_month: number;
  estimated: true;
  notice: string;
  notes: string[];
}

export type JobState =
  | "estimating" | "ready" | "scheduled" | "running" | "pausing" | "paused" | "completed" | "completed_with_errors"
  | "failed" | "cancelled" | "rolling_back" | "rolled_back";

export interface JobEstimate {
  items: number;
  bytes: number;
  /** `location.id` is null for the videos folder. */
  by_source: { location: { id: UUID | null; name: string }; items: number; bytes: number }[];
  destination: { free_bytes: number | null; quota_left: number | null; ok: boolean };
  already_there: number;
  problems: string[];
  sample: { track: { id: UUID; title: string; artists: string[] } | null; from: { id: UUID | null; name: string } | null; to: { id: UUID; name: string } | null }[];
  /** Phase 34: audio a replication leaves out because the same content is on the destination already. */
  identical?: number;
  media?: { audio: number; video: number; variant: number };
  /** A rule's run that stopped at its cap: the next batch follows when it finishes. */
  more?: boolean;
  cost?: JobCostEstimate | null;
  /** How long the bytes take at the background bandwidth limit; null without a limit. */
  duration_s?: number | null;
  rate_mbps?: number | null;
}

interface JobBase {
  id: UUID;
  name: string | null;
  state: JobState;
  selection: Selection;
  destination: { id: UUID; name: string; tier: StorageTier };
  verify: "checksum" | "size";
  schedule_at: ISODateTime | null;
  trigger: "manual" | "rule" | "flow" | "on_import";
  rule: { id: UUID; name: string } | null;
  items_total: number;
  items_done: number;
  items_failed: number;
  items_skipped: number;
  bytes_total: number;
  bytes_done: number;
  estimate: JobEstimate | null;
  error: string | null;
  created_by: { id: UUID; display_name: string } | null;
  started_at: ISODateTime | null;
  finished_at: ISODateTime | null;
  created_at: ISODateTime;
}

export interface MigrationJob extends JobBase {
  delete_source: boolean;
}

export interface ReplicationJob extends JobBase {
  role: ReplicaRole;
}

export interface MigrationIn {
  name?: string | null;
  selection: Selection;
  destination_location_id: UUID;
  delete_source?: boolean;
  verify?: "checksum" | "size";
  schedule_at?: ISODateTime | null;
  /** Phase 34: start when the next billing period begins. */
  defer_to_next_billing_period?: boolean;
}

export interface ReplicationIn {
  name?: string | null;
  selection: Selection;
  destination_location_id: UUID;
  role?: ReplicaRole;
  verify?: "checksum" | "size";
  schedule_at?: ISODateTime | null;
  defer_to_next_billing_period?: boolean;
}

export type JobItemState = "pending" | "copying" | "verifying" | "switching" | "done" | "skipped" | "failed" | "rolled_back";

export interface JobItem {
  id: UUID;
  asset_type: string;
  track: { id: UUID; title: string; artists: string[] } | null;
  /** Phase 34: video items. */
  video?: { id: UUID; title: string } | null;
  /** Null for a video in the videos folder. */
  source: { id: UUID; name: string } | null;
  source_key: string;
  dest: { id: UUID; name: string } | null;
  dest_key: string | null;
  size_bytes: number | null;
  state: JobItemState;
  attempts: number;
  error: string | null;
  started_at: ISODateTime | null;
  finished_at: ISODateTime | null;
}

export type IntegrityResult = "ok" | "mismatch" | "missing" | "error" | "skipped";

export interface IntegrityCheck {
  id: UUID;
  asset_type: string;
  track: { id: UUID; title: string; artists: string[] } | null;
  location: { id: UUID; name: string };
  object_key: string;
  method: "sha256" | "provider_checksum" | "content_md5" | "size";
  result: IntegrityResult;
  detail: string | null;
  checked_at: ISODateTime;
}

export interface IntegritySummary {
  checked_7d: number;
  failed_7d: number;
  last_checked_at: ISODateTime | null;
}

// --- usage and reports --------------------------------------------------------------------------------------------

export interface UsageDay {
  day: string;
  stored_bytes: number | null;
  uploaded_bytes: number;
  downloaded_bytes: number;
  requests_class_a: number;
  requests_class_b: number;
  cache_hits: number;
  cache_misses: number;
  replication_bytes: number;
  migration_bytes: number;
  estimated_cost: number | null;
}

export interface LocationUsage {
  location: { id: UUID; name: string; tier: StorageTier };
  days: UsageDay[];
  totals: Omit<UsageDay, "day" | "stored_bytes"> & { stored_bytes: number | null };
  month_to_date_estimate: number | null;
  projected_month_estimate: number | null;
  thresholds: Thresholds;
  background_restricted: boolean;
  restricted_reason: string | null;
}

export interface UsageReport {
  currency: string | null;
  /** Always true: Sonara estimates from its own counts and your prices; it never reads provider billing. */
  estimated: true;
  locations: LocationUsage[];
  cache_hit_ratio: number | null;
}

export interface StorageReportFile {
  id: string;
  url: string;
  created_at: ISODateTime;
}
