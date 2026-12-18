/**
 * Sonara Vault (Phase 40): the API shapes the Vault center's operations pages read (W1), written from the server's
 * schemas and services (`server/sonara/schemas/vault*.py`, `services/vault/*`) and `docs/API.md` → "Vault". Fields the
 * server sends as free-form JSON (coverage, counts, capabilities, progress) are typed by the keys the pages read; the
 * rest stays `unknown`. The recovery pages (W2) keep their shapes in their own files.
 * Not desktop-synced; no `next/*` imports.
 */
import type { ISODateTime, UUID } from "@/lib/api/types";

// --- vocabularies (server `models/vault.py`, `services/vault/registry.py`) --------------------------------------------

export const JOB_KINDS = ["backup", "verify", "restore", "restore_test", "retention", "gc", "protect", "purge", "trash", "reindex", "sync", "rotate_key", "report", "rollback"] as const;
export type JobKind = (typeof JOB_KINDS)[number];
export const JOB_STATUSES = ["queued", "running", "waiting", "paused", "completed", "failed", "cancelled"] as const;
export type JobStatus = (typeof JOB_STATUSES)[number];
export const ACTIVE_JOB_STATUSES: readonly JobStatus[] = ["queued", "running", "waiting", "paused"];
export type JobOrigin = "manual" | "schedule" | "flow" | "operation" | "cli" | "system";

export const POINT_KINDS = ["full", "incremental", "differential", "metadata", "media", "configuration", "operation", "upgrade", "legacy"] as const;
export type PointKind = (typeof POINT_KINDS)[number];
export const POINT_STATUSES = ["creating", "complete", "partial", "failed", "expired", "deleted"] as const;
export type PointStatus = (typeof POINT_STATUSES)[number];
export const VERIFICATION_STATES = ["none", "uploaded", "integrity_verified", "sample_restore_passed", "full_restore_tested", "failed"] as const;
export type VerificationState = (typeof VERIFICATION_STATES)[number];
/** Levels a verification job can be asked for (cumulative; `full_restore` comes only from restore tests). */
export const VERIFY_LEVELS = ["manifest", "existence", "size", "checksum", "decrypt", "database", "chain", "sample_restore"] as const;
export type VerifyLevel = (typeof VERIFY_LEVELS)[number] | "full_restore";

export const BACKUP_TYPES = ["full", "incremental", "differential", "metadata", "media", "configuration"] as const;
export type BackupType = (typeof BACKUP_TYPES)[number];
/** Data categories, in the server registry's order. */
export const CATEGORIES = ["database", "configuration", "secret_key", "artwork", "audio", "retired_audio", "videos", "originals", "extensions"] as const;
export type Category = (typeof CATEGORIES)[number];
export const MEDIA_CATEGORIES: readonly Category[] = ["artwork", "audio", "retired_audio", "videos", "originals", "extensions"];

export type CopyState = "uploading" | "stored" | "verified" | "failed" | "missing" | "deleted";
export type DestinationHealth = "ok" | "degraded" | "unavailable" | "unknown";
export type DestinationRole = "local_rollback" | "independent" | "unknown";
export type DeclaredRole = "auto" | "local_rollback" | "independent";
export type Encryption = "none" | "age";
export type ImmutabilityLevel = "provider_enforced" | "provider_enforced_removable" | "application_only" | "none" | "unknown";

export type Severity = "info" | "warning" | "critical";
export type Requirement = "required" | "best_effort" | "off";
export const OPERATION_STATUSES = ["protecting", "protected", "blocked", "overridden", "running", "completed", "failed", "rolled_back"] as const;
export type OperationStatus = (typeof OPERATION_STATUSES)[number];
export const OPERATION_ORIGINS = ["request", "task", "flow", "migration", "cli", "system"] as const;
export type OperationOrigin = (typeof OPERATION_ORIGINS)[number];
export const REPORT_KINDS = ["backup_summary", "protection", "restore_test", "usage"] as const;
export type ReportKind = (typeof REPORT_KINDS)[number];
export type ProtectionTarget = "none" | "3-2-1" | "3-2-1-1-0";
export type CheckStatus = "met" | "not_met" | "unknown";
export type ObjectiveStatus = "met" | "at_risk" | "missed" | "unknown";

// --- jobs ------------------------------------------------------------------------------------------------------------

export interface VaultJob {
  id: UUID;
  kind: JobKind | string;
  status: JobStatus;
  step: string | null;
  /** Why a waiting job waits: `slot`, `transfer`, `quota`, `destination`, `retry`, `approval`, `key_not_exported`, `recovery_mode`, `lock`, `backup`… */
  waiting_for: string | null;
  origin: JobOrigin | string;
  priority: number;
  policy_id: UUID | null;
  point_id: UUID | null;
  destination_id: UUID | null;
  restore_id: UUID | null;
  test_id: UUID | null;
  operation_id: UUID | null;
  progress: Record<string, unknown>;
  params: Record<string, unknown>;
  /** `waiting_detail`: the job's own words about what it waits for. */
  result: Record<string, unknown>;
  error: string | null;
  attempts: number;
  next_attempt_at: ISODateTime | null;
  cancel_requested: boolean;
  pause_requested: boolean;
  created_by_id: UUID | null;
  created_at: ISODateTime;
  started_at: ISODateTime | null;
  finished_at: ISODateTime | null;
}

export interface CursorPage<T> {
  items: T[];
  next_cursor: string | null;
}

export interface JobAccepted {
  job: VaultJob;
}

// --- recovery points -------------------------------------------------------------------------------------------------

/** A category's state in a point: `complete`, `partial`, `excluded`, `not_configured` (also `not_applicable`). */
export interface CategoryCoverage {
  state: "complete" | "partial" | "excluded" | "not_configured" | "not_applicable" | string;
  reasons?: string[];
  /** Why an excluded category is out (`from_environment`, `remote_unencrypted`, `in_database`, `missing`). */
  reason?: string;
  note?: string;
  assets?: number;
  bytes?: number;
  missing?: number;
  changed?: number;
  skipped?: number;
  tables?: number | null;
  rows?: number | null;
}

export interface PointCoverage {
  categories?: Partial<Record<Category | string, CategoryCoverage>>;
  /** What is rebuilt rather than backed up: key → label. */
  regenerable?: Record<string, string>;
  regenerable_note?: string;
  excluded_roots?: { id: string; name: string; reason: string }[];
  full_reason?: string | null;
  /** Managers only. */
  destinations?: Record<string, { state: "stored" | "failed" | string; complete?: boolean; reason?: string; error?: string | null }>;
  budget?: unknown;
}

export interface PointCounts {
  tables?: number;
  rows?: number;
  files?: number;
  assets?: number;
  bytes_total?: number;
  bytes_new?: number;
  objects_new?: number;
  unchanged?: number;
  missing?: number;
  changed?: number;
  skipped?: number;
  deleted?: number;
  destinations?: number;
  stored_copies?: number;
}

export interface PointBoundary {
  snapshot_at?: ISODateTime;
  alembic_revision?: string;
  sonara_version?: string;
  server_version?: string;
}

export interface PointCopy {
  destination_id: UUID;
  destination_name: string;
  destination_kind: "builtin" | "location" | string;
  encrypted: boolean;
  state: CopyState | string;
  verify_level: string | null;
  verified_at: ISODateTime | null;
  bytes_new: number;
  objects_new: number;
  retain_until: ISODateTime | null;
  error: string | null;
  created_at: ISODateTime;
}

export interface RecoveryPoint {
  id: UUID;
  kind: PointKind | string;
  status: PointStatus | string;
  policy_id: UUID | null;
  policy_name: string | null;
  parent_id: UUID | null;
  base_id: UUID | null;
  categories: string[];
  coverage: PointCoverage;
  instance_complete: boolean;
  boundary: PointBoundary;
  counts: PointCounts;
  pinned: boolean;
  protected_until: ISODateTime | null;
  operation_id: UUID | null;
  verification: VerificationState | string;
  verified_at: ISODateTime | null;
  restore_tested_at: ISODateTime | null;
  legacy: boolean;
  note: string | null;
  /** Null without vault.manage. */
  error: string | null;
  created_by_id: UUID | null;
  created_at: ISODateTime;
  completed_at: ISODateTime | null;
  expires_at: ISODateTime | null;
  /** Null without vault.manage. */
  copies: PointCopy[] | null;
}

export interface PointFilters {
  policy_id?: UUID;
  destination_id?: UUID;
  kind?: PointKind;
  status?: PointStatus;
  verification?: VerificationState;
  since?: ISODateTime;
  until?: ISODateTime;
  limit?: number;
  cursor?: string;
}

export interface Verification {
  id: UUID;
  point_id: UUID;
  destination_id: UUID | null;
  level: string;
  status: "running" | "passed" | "failed" | "partial" | "error" | string;
  checked: number;
  failed: number;
  details: Record<string, unknown>;
  job_id: UUID | null;
  started_at: ISODateTime | null;
  finished_at: ISODateTime | null;
}

export interface BackupRequest {
  policy_id?: UUID;
  kind?: BackupType;
  categories?: string[];
  destination_ids?: UUID[];
  note?: string;
}

export interface EstimatedCost {
  amount: number;
  currency: string;
  estimate: true;
  notice: string;
}

export interface BackupPreview {
  kind: string;
  planned_kind: string;
  full_reason: string | null;
  policy_id: UUID | null;
  categories: string[];
  database: { bytes: number; tables: number } | null;
  configuration: boolean;
  media: Record<string, { assets?: number; bytes?: number }>;
  excluded_roots: { id: string; name: string; reason: string }[];
  assets: number;
  bytes: number;
  destinations: {
    id: UUID;
    name: string;
    kind: string;
    encrypted: boolean;
    new_bytes: number;
    new_assets: number;
    reused_bytes: number;
    unchanged_assets: number;
    to_hash_assets: number;
    to_hash_bytes: number;
    transfer_bytes: number;
    estimated_duration_s: number | null;
    estimated_monthly_cost: EstimatedCost | null;
    warnings: string[];
    budget?: unknown;
  }[];
  warnings: { code: string; destination_id?: UUID }[];
  estimate: true;
}

/** One point in the retention preview. */
export interface RetentionPoint {
  point_id: UUID;
  policy_id: UUID | null;
  policy_name: string | null;
  from_deleted_policy: boolean;
  group: string;
  kind: string;
  status: string;
  created_at: ISODateTime;
  verification: string;
  pinned: boolean;
  keep: boolean;
  reasons: string[];
  labels: string[];
  blockers: string[];
  expires_at: ISODateTime | null;
  removable: boolean;
}

export interface RetentionPreview {
  summary: { points: number; keep: number; remove: number; waiting_for_lock: number };
  points: RetentionPoint[];
}

// --- destinations ----------------------------------------------------------------------------------------------------

export interface FailureDomain {
  hardware_group?: string;
  site?: "onsite" | "offsite" | "unknown";
  provider_account?: string;
  region?: string;
  offline?: boolean;
  notes?: string;
}

export interface Immutability {
  level: ImmutabilityLevel;
  label: string;
  detail: string;
  offline: boolean;
  retain_days: number | null;
}

export interface DestinationCapabilities {
  provider?: string | null;
  versioning?: string | boolean | null;
  object_lock?: { status?: string; mode?: string | null; default_days?: number | null } | null;
  lifecycle?: { status?: string; rules?: number | null; noncurrent_expiration?: unknown } | null;
  checked_at?: ISODateTime | null;
  [key: string]: unknown;
}

export interface VaultDestination {
  id: UUID;
  name: string;
  kind: "builtin" | "location";
  enabled: boolean;
  storage_location: { id: UUID; name: string; provider_kind: string | null; flavor: string | null } | null;
  prefix: string | null;
  encryption: Encryption;
  /** The key's database id (not its public `vk_…` id), label and status. */
  key: { id: UUID; label: string; status: "active" | "retired" } | null;
  role_declared: DeclaredRole;
  role: DestinationRole;
  role_label: string;
  role_source: "detected" | "declared" | "default";
  role_reasons: string[];
  role_contradicted: boolean;
  failure_domain: FailureDomain;
  capabilities: DestinationCapabilities;
  capability_errors: Record<string, unknown>;
  immutability: Immutability;
  immutable_days: number | null;
  quota_bytes: number | null;
  health: DestinationHealth;
  last_check_at: ISODateTime | null;
  last_error: string | null;
  usage: { stored_bytes: number; objects: number; points: number; quota_bytes: number | null };
  empty: boolean;
  created_at: ISODateTime;
  updated_at: ISODateTime;
}

export interface DestinationCreate {
  name: string;
  storage_location_id: UUID;
  prefix?: string;
  encryption?: Encryption;
  role_declared?: DeclaredRole;
  failure_domain?: FailureDomain;
  immutable_days?: number | null;
  quota_bytes?: number | null;
  enabled?: boolean;
}

export type DestinationPatch = Partial<Pick<DestinationCreate, "name" | "prefix" | "encryption" | "role_declared" | "failure_domain" | "immutable_days" | "quota_bytes" | "enabled">>;

export interface DestinationTest {
  ok: boolean;
  steps: { step: "connect" | "write" | "read" | "delete" | "repository" | string; ok: boolean | null; ms: number | null; error: string | null }[];
  error: string | null;
  health: DestinationHealth;
  immutability: Immutability;
}

// --- policies --------------------------------------------------------------------------------------------------------

export type ScheduleMode = "manual" | "interval" | "hourly" | "daily" | "weekly" | "monthly" | "quarterly" | "yearly" | "cron";
export const WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"] as const;
export type Weekday = (typeof WEEKDAYS)[number];

export interface PolicySchedule {
  mode: ScheduleMode;
  time?: string;
  days?: Weekday[];
  day_of_month?: number | null;
  /** `yearly`: 1 to 12. */
  month?: number | null;
  /** `quarterly`: the first, second or third month of each quarter. */
  month_of_quarter?: number | null;
  every_minutes?: number | null;
  minute?: number | null;
  cron?: string | null;
  /** Null: the `vault.timezone` setting. */
  timezone?: string | null;
  jitter_s?: number;
  catch_up?: boolean;
}

export interface PolicyRetention {
  last?: number;
  hourly?: number;
  daily?: number;
  weekly?: number;
  monthly?: number;
  yearly?: number;
  within_days?: number;
  min_verified?: number;
}

export interface PolicyFields {
  name: string;
  description: string | null;
  enabled: boolean;
  needs_review: boolean;
  backup_type: BackupType;
  categories: string[];
  library_root_ids: UUID[] | null;
  destination_ids: UUID[];
  schedule: PolicySchedule;
  full_every: { runs?: number; days?: number };
  encryption_required: boolean;
  compression: "auto" | "none" | "gzip";
  retention: PolicyRetention;
  verification: { every_days?: number; sample_percent?: number; full_every_days?: number };
  restore_test: { every_days?: number; scope?: "metadata" | "sample_media" | "full" };
  limits: { max_storage_bytes?: number; max_transfer_bytes_month?: number; max_cost_month?: number; currency?: string };
  priority: "essential" | "normal" | "low";
  failure: { retries?: number; notify_after?: number; block_protected_operations?: boolean };
  notify: { min_severity?: Severity };
  rpo_minutes: number | null;
  rto_minutes: number | null;
  protection_target: ProtectionTarget;
}

export interface AssessmentCheck {
  key: "copies" | "failure_domains" | "offsite" | "immutable" | "zero_errors" | string;
  status: CheckStatus;
  reason: string;
  value?: number;
  required?: number;
  required_by_target: boolean;
}

export interface Assessment {
  target: ProtectionTarget;
  met: CheckStatus | null;
  checks: AssessmentCheck[];
  destinations: { id: UUID; name: string; role: DestinationRole; offsite: boolean | null; immutable: boolean | null; encryption: Encryption; domain_label: string | null }[];
}

export interface PolicyState {
  last_run_at?: ISODateTime;
  last_success_at?: ISODateTime;
  last_failure_at?: ISODateTime;
  last_point_id?: UUID;
  missed?: number;
  skipped?: number;
  last_skipped_at?: ISODateTime;
  last_skip_reason?: string;
  next_run_at?: ISODateTime;
}

export interface VaultPolicy extends PolicyFields {
  id: UUID;
  origin: "user" | "official" | "template" | "legacy";
  profile_key: string | null;
  destinations: { id: UUID; name: string | null }[];
  schedule_description: string;
  timezone: string;
  next_run_at: ISODateTime | null;
  state: PolicyState;
  points: { total: number } & Partial<Record<PointStatus, number>>;
  assessment: Assessment | null;
  created_by_id: UUID | null;
  created_at: ISODateTime;
  updated_at: ISODateTime;
}

export interface ProfileRequirement {
  key: "count" | "encrypted" | "independent" | "offsite" | string;
  label: string;
  min?: number;
}

export interface OfficialProfile {
  key: string;
  name: string;
  summary: string;
  description: string;
  usable: boolean;
  policy: Partial<PolicyFields>;
  requirements: ProfileRequirement[];
  dependencies: string[];
  settings_link: { group: string; keys: string[]; href: string } | null;
  policies: { id: UUID; name: string; enabled: boolean; customized: boolean }[];
}

export type AssignmentTarget = "global" | "library" | "collection" | "operation";

export interface Assignment {
  id: UUID;
  policy_id: UUID;
  policy_name: string | null;
  target_kind: AssignmentTarget;
  target_id: string | null;
  required: boolean;
  created_at: ISODateTime;
}

export interface ReviewNote {
  field: string;
  message: string;
}

export interface PolicyImportReview {
  needs_review: boolean;
  turned_off: ReviewNote[];
  stripped: ReviewNote[];
  ignored: ReviewNote[];
  /** What the exported policy's destinations were like (choose matching ones here). */
  destinations: { offsite: boolean; encrypted: boolean; independent: boolean; immutable: boolean; label: string }[];
}

// --- schedule --------------------------------------------------------------------------------------------------------

export interface ScheduleItem {
  policy_id: UUID;
  policy_name: string;
  enabled: boolean;
  needs_review: boolean;
  mode: ScheduleMode;
  description: string;
  timezone: string;
  jitter_s: number;
  jitter_applied_s: number;
  catch_up: boolean;
  next_runs: ISODateTime[];
  last_success_at: ISODateTime | null;
  overdue: boolean;
  expected_every_minutes: number | null;
  missed: number;
  skipped: number;
  last_skipped_at: ISODateTime | null;
  last_skip_reason: string | null;
  last_run_at: ISODateTime | null;
  last_failure_at: ISODateTime | null;
}

// --- usage -----------------------------------------------------------------------------------------------------------

export interface UsageRecord {
  month: string;
  destination_id: UUID;
  destination_name: string | null;
  policy_id: UUID | null;
  policy_name: string | null;
  policy_deleted: boolean;
  bytes_uploaded: number;
  bytes_downloaded: number;
  requests: number;
  stored_bytes: number;
  estimated_cost: number | null;
  currency: string | null;
}

export interface Usage {
  since: string;
  records: UsageRecord[];
  destinations: { id: UUID; name: string; stored_bytes: number; quota_bytes: number | null; referenced_bytes: number; dedup_saved_bytes: number; priced: boolean }[];
  policies: { id: UUID; name: string; limits: PolicyFields["limits"]; stored_bytes: number; transferred_bytes_month: number; estimated_cost_month: number | null; currency: string | null }[];
  estimate_notice: string;
}

// --- overview and health ---------------------------------------------------------------------------------------------

export interface PointBrief {
  id: UUID;
  kind: string;
  status: string;
  policy_id: UUID | null;
  created_at: ISODateTime;
  completed_at: ISODateTime | null;
  verification: string;
  verified_at: ISODateTime | null;
}

export interface VaultAlert {
  id: UUID;
  kind: string;
  severity: Severity;
  subject_type: string | null;
  subject_id: string | null;
  message: string;
  opened_at: ISODateTime;
  last_seen_at: ISODateTime;
}

export interface Overview {
  generated_at: ISODateTime;
  last_successful_backup: PointBrief | null;
  last_verified_point: PointBrief | null;
  last_restore_test: { id: UUID; point_id: UUID | null; scope: string; finished_at: ISODateTime | null; duration_s: number | null } | null;
  protected_recordings: { total: number; protected: number; protected_independent: number };
  unprotected_assets: number;
  storage_usage: { stored_bytes: number; object_count: number; destinations: { id: UUID; name: string; stored_bytes: number; quota_bytes: number | null }[] };
  dedup_savings: { identical_content_bytes: number; reused_bytes: number | null; bytes: number };
  recovery_points: { total: number; by_status: Partial<Record<string, number>> };
  recoverable_deleted_items: number;
  destination_health: { by_health: Partial<Record<DestinationHealth, number>>; independent: number; total: number };
  encryption: {
    keys_active: number;
    keys_retired: number;
    keys: { key_id: string; label: string; created_at: ISODateTime; recovery_paths: { recovery_kit: boolean; passphrase: boolean; offline_recipients: number }; independent_path: boolean }[];
    destinations_encrypted: number;
    destinations_total: number;
    without_recovery_path: number;
  };
  retention: { expiring_within_7_days: number; pinned: number; held: number; last_run: { job_id: UUID; status: string; finished_at: ISODateTime | null } | null };
  objectives: { by_status: Record<ObjectiveStatus, number>; policies: { policy_id: UUID; name: string; status: ObjectiveStatus; rpo: string | null; rto: string | null }[] };
  estimated_costs: { month: string; estimate: true; totals: { currency: string; amount: string }[]; bytes_uploaded: number; bytes_downloaded: number; requests: number } | null;
  warnings: { by_severity: Partial<Record<Severity, number>>; alerts: VaultAlert[] };
  /** Null: not assessed. */
  three_two_one: Record<string, unknown> | null;
}

export interface Objectives {
  status: ObjectiveStatus;
  reasons: string[];
  newest_point_id?: UUID | null;
  newest_point_at: ISODateTime | null;
  point_age_minutes?: number | null;
  rpo_minutes: number | null;
  rpo?: "met" | "violated" | "not_set";
  independent_copy: boolean;
  verified: boolean;
  latest_verified_at?: ISODateTime | null;
  minutes_since_verified?: number | null;
  restore_tested: boolean;
  last_restore_test_at?: ISODateTime | null;
  restore_test_overdue?: boolean;
  rto_minutes?: number | null;
  rto?: "met" | "violated" | "at_risk" | "unknown" | "not_set";
  restore_minutes?: {
    measured: { seconds: number; source: "restore_test" | "restore"; measured_at: ISODateTime | null } | null;
    estimated: { seconds: number; bytes: number; throughput_bps: number } | null;
  };
  coverage?: Record<string, string>;
}

export interface Health {
  checked_at: ISODateTime;
  policies: { id: UUID; name: string; enabled: boolean; categories: string[]; destination_ids: UUID[]; objectives: Objectives }[];
  destinations: {
    id: UUID;
    name: string;
    kind: string;
    enabled: boolean;
    health: DestinationHealth;
    role: DestinationRole;
    encrypted: boolean;
    last_check_at: ISODateTime | null;
    last_error: string | null;
    stored_bytes: number;
    object_count: number;
    quota_bytes: number | null;
    copies: Record<string, number>;
    objects: Record<string, number>;
    damaged_objects: number;
    missing_objects: number;
  }[];
  alerts: VaultAlert[];
  alert_counts: Partial<Record<Severity, number>>;
  categories: { category: string; label: string; status: "complete" | "partial" | "excluded" | "not_applicable" | "missing" | "not_configured" | string; policies: number; opt_in: boolean; protected: boolean }[];
  unprotected_categories: string[];
  unprotected_assets: {
    audio: { total: number; unprotected: number; no_copy: number };
    video: { total: number; unprotected: number; no_copy: number };
    artwork: { total: number; unprotected: number; no_copy: number };
    total_unprotected: number;
    independent_destinations: number;
  };
  pitr: {
    status: "configured_outside" | "not_configured" | "unknown";
    message: string;
    archive_mode: string | null;
    archive_target_set: boolean | null;
    archiver: { archived_count: number; failed_count: number; last_archived_at: ISODateTime | null; last_failed_at: ISODateTime | null } | null;
    sonara_feature: false;
  };
}

// --- keys ------------------------------------------------------------------------------------------------------------

export type RecoveryPath = "kit" | "passphrase" | "offline";

export interface VaultKey {
  key_id: string;
  label: string;
  recipient: string;
  status: "active" | "retired";
  created_at: ISODateTime;
  retired_at: ISODateTime | null;
  kit_exported_at: ISODateTime | null;
  passphrase_set_at: ISODateTime | null;
  offline_recipients: { label: string | null; recipient: string; added_at: ISODateTime | null }[];
  recovery_paths: RecoveryPath[];
  independent_recovery: boolean;
  destinations: { id: UUID; name: string; kind: string }[];
  rotation_job_id: UUID | null;
}

/** The recovery kit: answered once per request, never cached or kept. */
export interface RecoveryKit {
  key_id: string;
  filename: string;
  kit: string;
}

// --- settings, protection, notifications -----------------------------------------------------------------------------

export interface VaultSettings {
  timezone: string;
  max_concurrent_jobs: number;
  operation_destination_id: UUID | null;
  operation_points_days: number;
  operation_point_max_age_min: number;
  protection: Record<string, Requirement>;
  recycle_bin_days: number;
  recycle_bin_purge_files: boolean;
  revision_days: number;
  revision_max_per_entity: number;
  revision_window_min: number;
  metadata_history_days: number;
  notification_min_severity: Severity;
  digest_frequency: "off" | "daily" | "weekly";
  weekly_report: boolean;
}

export interface ProtectionRule {
  kind: string;
  label: string;
  /** What protection means for it: rows, media, database, revision, record, none. */
  protects: string;
  default: Requirement;
  setting: Requirement | null;
  policies: { id: UUID; name: string }[];
  requirement: Requirement;
  source: "assignment" | "setting" | "default";
  configurable: boolean;
}

export interface ProtectionRules {
  items: ProtectionRule[];
  operation_destination_id: UUID | null;
  operation_points_days: number;
  operation_point_max_age_min: number;
}

export type Frequency = "instant" | "daily" | "weekly";

export interface NotificationPrefs {
  frequency: Frequency;
  chosen_frequency: Frequency | null;
  default_frequency: Frequency;
  digests_available: boolean;
  min_severity: Severity;
  chosen_min_severity: Severity | null;
  default_min_severity: Severity;
  muted: boolean;
  always_sent: string[];
  digest_lines: { key: string; events: string[] }[];
  last_digest_at: string | null;
}

// --- protected operations --------------------------------------------------------------------------------------------

export interface VaultOperation {
  id: UUID;
  kind: string;
  label: string;
  status: OperationStatus;
  requirement: Requirement;
  origin: OperationOrigin | string;
  actor_id: UUID | null;
  summary: string;
  affected: Record<string, unknown>;
  point_id: UUID | null;
  snapshot_ids: UUID[];
  protected_files: number;
  override: { reason?: string; by?: string; at?: string; [key: string]: unknown } | null;
  error: string | null;
  pending: boolean;
  job_id: UUID | null;
  created_at: ISODateTime;
  finished_at: ISODateTime | null;
}

export interface OperationFilters {
  kind?: string;
  status?: OperationStatus;
  origin?: OperationOrigin;
  cursor?: string;
  limit?: number;
}

export interface RollbackPreview {
  operation_id: UUID;
  kind: string;
  status: string;
  rows: Record<string, number>;
  row_conflicts: number;
  files: Record<string, unknown>;
  possible: boolean;
  problems: string[];
  notes: string[];
}

export interface RollbackResult {
  rows: Record<string, number>;
  files: Record<string, unknown> | null;
  job: VaultJob | null;
  operation: VaultOperation;
}

// --- reports ---------------------------------------------------------------------------------------------------------

export interface ReportBrief {
  id: UUID;
  kind: ReportKind;
  label: string;
  period_start: ISODateTime;
  period_end: ISODateTime;
  origin: "manual" | "schedule" | "flow" | "system";
  created_at: ISODateTime;
}

export interface VaultReport extends ReportBrief {
  data: Record<string, unknown>;
  created_by_id: UUID | null;
}
