/**
 * Sonara Storage (Phase 31): the shapes of the `/api/v1/storage` API and the storage parts of other APIs.
 * Shared by every storage screen; the server matches these (docs/API.md, "Storage").
 */
import type { ISODateTime, UUID } from "@/lib/api/types";

export type StorageKind = "local" | "s3" | "module";
export type S3Flavor = "aws" | "r2" | "b2" | "wasabi" | "mega" | "minio" | "garage" | "gcs" | "generic";
export type LocalFlavor = "disk" | "smb" | "nfs";
export type AddressingStyle = "auto" | "path" | "virtual";
export type LocationPurpose = "library" | "general";
export type LocationMode = "read_write" | "read_only";
export type StorageTier = "hot" | "warm" | "cold" | "archive";
/** "gateway" (Phase 34): through the location's cloud gateway, which enforces transfer limits strictly. */
export type StreamingMode = "proxied" | "direct" | "auto" | "gateway";
export type CachePreference = "default" | "always" | "never";
/** Phase 34: how a location's copies rank for clients on a local network, and for remote clients. */
export type RoutePreference = "prefer" | "allow" | "avoid";
export type HealthStatus = "unknown" | "healthy" | "degraded" | "unavailable";
export type Availability = "available" | "cached" | "unavailable" | "archived" | "missing";

export type StorageCapability =
  | "list" | "head" | "read" | "range_read" | "write" | "multipart_upload" | "server_side_copy" | "delete"
  | "checksum_sha256" | "content_md5" | "presigned_urls" | "cors_config" | "versioning" | "storage_classes"
  | "archive_restore" | "usage_report" | "event_notifications" | "conditional_write";

/** Content types that routing rules and locations accept (contract §10; Phase 36: `audio_backups`, the backups of
 * replaced audio that Sonara Quality keeps). */
export type StorageContentType =
  | "audio" | "lossless" | "archived" | "video" | "album_artwork" | "artist_artwork" | "backups" | "lyrics"
  | "analysis" | "waveform" | "acquisition_temp" | "transcode_cache" | "module_assets" | "audio_backups";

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
  /** The provider's pricing profile (Phase 34); its locations' own prices override it key by key. */
  pricing?: ProviderPricing;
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
  pricing?: ProviderPricing;
  credential?: CredentialIn;
}

/** A pricing tier: `price` per GB (or GB-month) up to `up_to` GB of the period's total (null: no limit). */
export interface PriceTier {
  up_to: number | null;
  price: number;
}

/**
 * Prices (Phase 34 profiles). On a location they override the provider's profile key by key. `per_1k_class_a`
 * (write and list) and `per_1k_class_b` (read) are the older request keys, used when the newer ones aren't set.
 */
export interface Pricing {
  currency?: string;
  source?: "manual" | "preset";
  preset?: string;
  preset_as_of?: string;
  per_gb_month?: number | null;
  per_gb_egress?: number | null;
  per_gb_ingress?: number | null;
  per_1k_class_a?: number | null;
  per_1k_class_b?: number | null;
  per_1k_write?: number | null;
  per_1k_list?: number | null;
  per_1k_read?: number | null;
  retrieval_per_gb?: Record<string, number> | null;
  per_1k_restore?: number | null;
  minimum_storage_days?: number | null;
  free_storage_gb?: number | null;
  free_egress_gb?: number | null;
  free_class_a_requests?: number | null;
  free_class_b_requests?: number | null;
  free_egress_multiple_of_stored?: number | null;
  storage_tiers?: PriceTier[] | null;
  egress_tiers?: PriceTier[] | null;
  gateway_per_1m_requests?: number | null;
  gateway_compute_per_1m_requests?: number | null;
  /** The first day these prices apply (null or missing: always). Sent with a change: since when it applies (missing: today). */
  valid_from?: string | null;
  /** The prices before, oldest first (Phase 43): a change leaves the estimates of earlier days alone. */
  history?: Pricing[];
}

/** What only a provider's profile holds, because it's about the account's bill. */
export interface ProviderPricing extends Pricing {
  /** Overrides the installation's billing cycle start day. */
  billing_cycle_day?: number | null;
  /** What "GB" means in every price, allowance and tier: 10^9 bytes or 2^30 (GiB, also without it). */
  unit?: "gb" | "gib" | null;
  fixed_monthly?: number | null;
  minimum_monthly?: number | null;
  /** What a billing period is charged, in place of the single prices. */
  formula?: string | null;
  history?: ProviderPricing[];
}

/** What an own formula may use (`GET /storage/pricing-presets`). */
export interface FormulaHelp {
  variables: { key: string; label: string }[];
  functions: { key: string; label: string }[];
  max_length: number;
}

export interface Thresholds {
  monthly_cost_warning?: number | null;
  daily_egress_gb_limit?: number | null;
  restrict_background?: boolean;
  /** Also count direct streaming's estimated transfer (off: exact bytes only). */
  count_estimated?: boolean;
}

export type Measurement = "exact" | "estimated" | "reported" | "billed" | "mixed";
export type Enforcement = "strict" | "estimated";

/** What one delivery method can enforce (`GET /storage/enforcement`, `enforcement` on locations and flavors). */
export interface DeliveryCapability {
  available: boolean;
  enforcement: Enforcement;
  metering: "exact" | "estimated" | "reported";
  revocable: boolean;
  single_use: false;
  uses_server_bandwidth: boolean;
  active: boolean;
  note: string;
}

export interface EnforcementMatrix {
  direct: DeliveryCapability;
  proxied: DeliveryCapability;
  gateway: DeliveryCapability | null;
  mode: string;
  effective: "strict" | "estimated" | "mixed";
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
  /** Phase 34 (absent on older servers: "allow"). */
  route_local?: RoutePreference;
  route_remote?: RoutePreference;
  pricing: Pricing;
  /** The provider's profile with the location's own prices on top. */
  effective_pricing?: Pricing;
  thresholds: Thresholds;
  background_restricted: boolean;
  restricted_reason: string | null;
  enforcement?: EnforcementMatrix;
  /** Phase 34: an exhausted allowance may switch playback to this location (absent on older servers). */
  paid_fallback?: boolean;
  /** Phase 36: false makes it backup-only: playback never reads from it on its own (absent on older servers: true). */
  playback_allowed?: boolean;
  health: LocationHealth;
  capabilities: Partial<Record<StorageCapability, boolean>>;
  used_bytes: number | null;
  object_count: number | null;
  usage_checked_at: ISODateTime | null;
  library_root: { id: UUID; name: string } | null;
  events: { enabled: boolean; configured: boolean };
  /** Phase 34: the cloud gateway, when one is set up (absent on older servers). */
  gateway?: LocationGateway | null;
  last_test_at: ISODateTime | null;
  last_test_ok: boolean | null;
  created_at: ISODateTime;
}

/** A gateway secret as the API shows it: never the secret, only a fingerprint and dates. */
export interface GatewaySecret {
  id: UUID;
  fingerprint: string | null;
  set_at: ISODateTime | null;
  last_used_at: ISODateTime | null;
}

export interface LocationGateway {
  /** The Worker's https address. */
  url: string;
  secret: GatewaySecret | null;
  /** Still accepted during a rotation, until it's retired. */
  previous_secret: GatewaySecret | null;
  /** 0: no limit from this setting. */
  max_streams_per_user: number;
  /** What the Worker's settings need (wrangler.toml). */
  worker: { location_id: UUID; bucket: string | null; key_prefix: string };
}

/** `PATCH /storage/locations/{id}` `gateway`: `secret` is write-only; null removes the gateway. */
export interface GatewayIn {
  url: string;
  secret?: string;
  retire_previous?: boolean;
  max_streams_per_user?: number;
}

export interface LocationIn {
  provider_id: UUID;
  name: string;
  /** Phase 34: an exhausted allowance may switch playback to this location. */
  paid_fallback?: boolean;
  /** Phase 36: false makes it backup-only (refused for a library location). */
  playback_allowed?: boolean;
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
  route_local?: RoutePreference;
  route_remote?: RoutePreference;
  pricing?: Pricing;
  thresholds?: Thresholds;
}

/** The body of `PATCH /storage/locations/{id}`. */
export type LocationPatch = Partial<Omit<LocationIn, "provider_id">> & { gateway?: GatewayIn | null };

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

/** Phase 34: one stored streaming variant profile (settings group `storage_streaming`). */
export interface VariantProfile {
  key: string;
  label: string;
  codec: "opus" | "aac" | "mp3";
  bitrate_kbps: number;
  /** null: the source's (Opus is always 48 kHz). */
  sample_rate_hz: 44100 | 48000 | null;
  channels: 1 | 2;
  /** The streaming quality it serves while variants are on (its codec and bitrate replace the transcoding settings'). */
  quality: "high" | "standard" | "data_saver" | null;
  /** A general-purpose location the variants are uploaded to; null keeps them on this server. */
  location_id: UUID | null;
  enabled: boolean;
}

/** Phase 34: settings group `storage_streaming` (GET/PUT /settings/storage_streaming). */
export interface StorageStreamingSettings {
  local_networks: string[];
  variants_enabled: boolean;
  variant_profiles: VariantProfile[];
  variants_on_import: boolean;
  variants_on_request: boolean;
  variant_daily_limit: number;
}

/** Phase 34: GET /storage/variants. */
export interface VariantsOverview {
  enabled: boolean;
  made_today: number;
  daily_limit: number;
  profiles: {
    key: string;
    label: string;
    enabled: boolean;
    quality: string | null;
    encoding_key: string | null;
    counts: Partial<Record<"pending" | "generating" | "present" | "failed" | "outdated", number>>;
    stored_bytes: number;
  }[];
}

/** Phase 34: GET /storage/network. */
export interface NetworkInfo {
  network: "local" | "remote";
  client_ip: string | null;
  /** Phase 43: false when a trusted proxy didn't send the client's address: `client_ip` is the proxy's own. */
  client_known?: boolean;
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

/** Phase 34: per account and detection window, what counts as unusual streaming. */
export interface AbnormalUsageThresholds {
  transfer_mb: number;
  distinct_tracks: number;
  full_downloads: number;
  parallel_streams: number;
  signed_urls: number;
  requests: number;
  sessions: number;
  seeks: number;
}

export type ProtectiveActionKind = "notify" | "reduce_concurrency" | "disable_prefetch" | "suspend_cloud" | "require_reauth" | "force_proxy" | "restrict_account";

/** Settings group `storage_protection` (Phase 34, storage.manage): playback limits, proxied transfer bounds, abnormal usage detection. 0 turns a limit off. */
export interface StorageProtectionSettings {
  stream_requests_per_minute: number;
  signed_urls_per_minute: number;
  stream_lease_s: number;
  proxy_open_range_cap_mb: number;
  proxy_min_read_kb: number;
  reservation_step_kb: number;
  detection_enabled: boolean;
  detection_window_minutes: number;
  detection_persistence: number;
  detection_score: number;
  household_devices: number;
  thresholds: AbnormalUsageThresholds;
  responses: ProtectiveActionKind[];
  response_minutes: number;
  reduced_streams: number;
}

/** Phase 34: kinds of background transfer the background transfer manager limits. */
export type TransferKind = "replication" | "migration" | "scanning" | "metadata" | "fingerprinting" | "analysis" | "backups" | "restores" | "cache_warming";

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

/** `collections` (Phase 35): the owned recordings of Sonara Collections. */
export type SelectionKind = "tracks" | "albums" | "artists" | "playlists" | "collections" | "library_roots" | "locations" | "all";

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
  /** Phase 34 counters (absent from older servers). */
  requests_list?: number;
  requests_restore?: number;
  requests_background?: number;
  early_delete_byte_days?: number;
  direct_estimated_bytes?: number;
  gateway_bytes?: number;
  presigns?: number;
  gateway_requests?: number;
  estimated_cost: number | null;
}

export interface LocationUsage {
  location: { id: UUID; name: string; tier: StorageTier; provider_id?: UUID };
  currency?: string | null;
  days: UsageDay[];
  totals: Omit<UsageDay, "day" | "stored_bytes"> & { stored_bytes: number | null };
  breakdown?: Record<string, number> | null;
  month_to_date_estimate: number | null;
  projected_month_estimate: number | null;
  billing_period?: { start: string; end: string };
  pricing_source?: "location" | "provider" | null;
  thresholds: Thresholds;
  background_restricted: boolean;
  restricted_reason: string | null;
  notes?: string[];
}

export type UsagePeriod = "day" | "week" | "month" | "billing" | "custom";
export type TransferDimension = "day" | "provider" | "location" | "user" | "device" | "media_type" | "traffic_class" | "delivery" | "network";

/** Transfers grouped by one or more dimensions. `labels` are names (null for unknown); `keys` are ids or values. */
export interface TransferGroup {
  keys: Partial<Record<TransferDimension, string | null>>;
  labels: Partial<Record<TransferDimension, string | null>>;
  exact_bytes: number;
  estimated_bytes: number;
  requests: number;
  presigns: number;
  measurement: Measurement;
}

export interface BilledCharge {
  id: UUID;
  provider_id: UUID;
  period_start: string;
  /** Inclusive. */
  period_end: string;
  amount: number;
  currency: string;
  note: string | null;
  created_at: ISODateTime | null;
  measurement: "billed";
}

export interface ProviderCosts {
  id: UUID;
  name: string;
  kind: StorageKind;
  flavor: string;
  currency: string | null;
  pricing_source: "manual" | "preset" | null;
  preset: string | null;
  preset_as_of: string | null;
  locations: UUID[];
  billing_period: { start: string; end: string };
  estimated_to_date: number | null;
  projected: number | null;
  estimated_in_range: number | null;
  breakdown: Record<string, number> | null;
  billed_current_period: number | null;
  billed: BilledCharge[];
  comparison: { period_start: string; period_end: string; estimated: number | null; billed: number; currency: string | null }[];
}

export interface TransferAlert {
  scope: "installation" | "provider" | "location" | "user";
  scope_id: string | null;
  period: "day" | "week" | "month" | "billing";
  limit_gb: number;
  count_estimated: boolean;
}

export interface RequestAlert {
  scope: "installation" | "provider" | "location";
  scope_id: string | null;
  period: "day" | "week" | "month" | "billing";
  limit: number;
  count_estimated: boolean;
}

/** The `storage_budget` settings group (`/settings/storage_budget`). Everything is off until set. */
export interface BudgetSettings {
  billing_cycle_day: number;
  currency: string | null;
  monthly_allowance: number | null;
  provider_allowances: Record<UUID, number>;
  warning_percents: number[];
  emergency_suspend_percent: number | null;
  max_replication_storage_gb: number | null;
  max_background_requests: number | null;
  transfer_alerts: TransferAlert[];
  request_alerts: RequestAlert[];
  cache_hit_rate_floor: number | null;
  cache_hit_rate_days: number;
  cache_hit_rate_min_lookups: number;
}

export interface BudgetState {
  scope: "installation" | "provider";
  provider_id: UUID | null;
  name: string | null;
  period_start: string;
  period_end: string;
  estimated_cost: number | null;
  allowance: number | null;
  currency: string | null;
  percent: number | null;
  suspended: boolean;
  suspended_at: ISODateTime | null;
  background_paused: boolean;
  replication_paused: boolean;
  checked_at: ISODateTime | null;
  measurement: "estimated";
}

export interface BudgetOverview {
  settings: BudgetSettings;
  notice: string;
  states: BudgetState[];
  suspended: boolean;
}

export interface EnforcementEntry {
  location_id: UUID;
  name: string;
  provider: string | null;
  kind: StorageKind | null;
  mode: string;
  effective: "strict" | "estimated" | "mixed";
  capabilities: EnforcementMatrix;
}

/** Cloud Usage sections (Phase 34): present on servers that have them. */
export interface CloudUsageSections {
  measurements: Record<Exclude<Measurement, "mixed">, string>;
  transfer: {
    totals: { exact_bytes: number; estimated_bytes: number; requests: number; presigns: number };
    cloud: { exact_bytes: number; estimated_bytes: number };
    by_provider: TransferGroup[];
    by_location: TransferGroup[];
    by_user: TransferGroup[];
    by_device: TransferGroup[];
    by_media_type: TransferGroup[];
    by_delivery: TransferGroup[];
    by_network: TransferGroup[];
    by_traffic_class: TransferGroup[];
    daily: { day: string; exact_bytes: number; estimated_bytes: number }[];
  };
  cache: { hits: number; misses: number; hit_ratio: number | null; served_bytes: number; estimated_bytes_saved: number };
  operations: { write: number; list: number; read: number; restore: number; background: number; signed_links: number };
  replication: { replication_bytes: number; migration_bytes: number };
  providers: ProviderCosts[];
  budget: BudgetOverview;
  /** Every transfer allowance with what it has left this period (direct streaming counted from estimates: `note`). */
  allowances: {
    available: boolean;
    items: { scope: string; id: UUID | null; name: string; period?: string | null; resets_at?: string | null; limit_bytes?: number | null; used_bytes?: number | null; remaining_bytes?: number | null; exhausted?: boolean }[];
    note?: string | null;
  };
  active_streams: { available: boolean; total: number | null; remote: number | null };
  abnormal: { available: boolean; items: Record<string, unknown>[] };
  enforcement: EnforcementEntry[];
}

export interface UsageReport extends Partial<CloudUsageSections> {
  currency: string | null;
  /** Always true: Sonara estimates from its own counts and your prices; it never reads provider billing. */
  estimated: true;
  notice?: string;
  days?: number;
  period?: { kind: UsagePeriod | "days"; start: string; end: string };
  locations: LocationUsage[];
  cache_hit_ratio: number | null;
}

export interface StorageReportFile {
  id: string;
  url: string;
  csv_url?: string;
  transfers_csv_url?: string;
  created_at: ISODateTime;
  period?: { kind: string; start: string; end: string };
  dimensions?: TransferDimension[];
}

export interface ReportIn {
  period?: UsagePeriod;
  start?: string;
  end?: string;
  days?: number;
  dimensions?: TransferDimension[];
}

export interface PricingPreset {
  key: string;
  label: string;
  flavors: string[];
  as_of: string;
  url: string;
  notes: string[];
  notice: string;
  pricing: Pricing;
}
