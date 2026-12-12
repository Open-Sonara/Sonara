/**
 * Sonara Vault (Phase 40), W1: answers shaped like the server's and a fake API client for the operations pages' unit
 * tests (not used by the app). Test files route `@/lib/api/client` here with `vi.mock` and answer requests with
 * `fake.on(method, path, answer)`; an unanswered request fails with its path, so a test never passes on a guess.
 */
import { ApiError } from "@/lib/api/errors";
import type {
  Health,
  NotificationPrefs,
  Overview,
  ProtectionRule,
  ProtectionRules,
  RecoveryPoint,
  ScheduleItem,
  Usage,
  VaultAlert,
  VaultDestination,
  VaultJob,
  VaultKey,
  VaultOperation,
  VaultPolicy,
  VaultReport,
  VaultSettings,
} from "@/lib/vault/types";
import { emptyPolicy } from "@/lib/vault/policy-form";

export const IDS = {
  me: "0193a2b4-0000-7000-8000-000000000001",
  job: "0193a2b4-0000-7000-8000-0000000000c1",
  job2: "0193a2b4-0000-7000-8000-0000000000c2",
  point: "0193a2b4-0000-7000-8000-0000000000a1",
  point2: "0193a2b4-0000-7000-8000-0000000000a2",
  policy: "0193a2b4-0000-7000-8000-0000000000b1",
  builtin: "0193a2b4-0000-7000-8000-0000000000d1",
  remote: "0193a2b4-0000-7000-8000-0000000000d2",
  operation: "0193a2b4-0000-7000-8000-0000000000e1",
  report: "0193a2b4-0000-7000-8000-0000000000f1",
  alert: "0193a2b4-0000-7000-8000-000000000101",
} as const;

export const AT = "2026-12-01T10:00:00Z";

type Handler = (body: unknown, query: Record<string, unknown> | undefined) => unknown;
export interface FakeCall {
  method: string;
  path: string;
  body: unknown;
  query: Record<string, unknown> | undefined;
}

export const fake = {
  routes: new Map<string, Handler>(),
  calls: [] as FakeCall[],
  reset() {
    this.routes.clear();
    this.calls.length = 0;
  },
  /** Answer `METHOD /path` (a value, or a function of the body and query; throw an ApiError to refuse). */
  on(method: string, path: string, answer: unknown) {
    this.routes.set(`${method} ${path}`, typeof answer === "function" ? (answer as Handler) : () => answer);
  },
  sent(method: string, path: string): FakeCall[] {
    return this.calls.filter((c) => c.method === method && c.path === path);
  },
  async request(method: string, path: string, body: unknown, query: Record<string, unknown> | undefined): Promise<unknown> {
    this.calls.push({ method, path, body, query });
    const handler = this.routes.get(`${method} ${path}`);
    if (!handler) throw new ApiError({ status: 599, code: "unrouted", message: `No fake answer for ${method} ${path}` });
    return handler(body, query);
  },
};

/** The `api` and `apiRequest` replacements for `vi.mock("@/lib/api/client", ...)`. */
export function fakeClient() {
  const call =
    (method: string, hasBody: boolean) =>
    (path: string, a?: unknown, b?: unknown): Promise<unknown> => {
      const options = (hasBody ? b : a) as { query?: Record<string, unknown> } | undefined;
      return fake.request(method, path, hasBody ? a : undefined, options?.query);
    };
  return {
    api: { get: call("GET", false), post: call("POST", true), put: call("PUT", true), patch: call("PATCH", true), delete: call("DELETE", false) },
    apiRequest: (path: string, options: { method?: string; body?: unknown; query?: Record<string, unknown> } = {}) => fake.request(options.method ?? "GET", path, options.body, options.query),
  };
}

export function apiError(status: number, code: string, message: string, details: Record<string, unknown> = {}): ApiError {
  return new ApiError({ status, code, message, details });
}

export function invalid(fields: Record<string, string[]>): ApiError {
  return new ApiError({ status: 422, code: "validation_error", message: "Some fields are invalid.", details: { fields } });
}

export function job(over: Partial<VaultJob> = {}): VaultJob {
  return {
    id: IDS.job, kind: "backup", status: "running", step: null, waiting_for: null, origin: "manual", priority: 50, policy_id: IDS.policy, point_id: null, destination_id: null,
    restore_id: null, test_id: null, operation_id: null, progress: {}, params: {}, result: {}, error: null, attempts: 1, next_attempt_at: null, cancel_requested: false,
    pause_requested: false, created_by_id: IDS.me, created_at: AT, started_at: AT, finished_at: null, ...over,
  };
}

export function point(over: Partial<RecoveryPoint> = {}): RecoveryPoint {
  return {
    id: IDS.point, kind: "full", status: "complete", policy_id: IDS.policy, policy_name: "Nightly", parent_id: null, base_id: null, categories: ["database", "configuration", "audio"],
    coverage: { categories: { database: { state: "complete" }, configuration: { state: "complete" }, audio: { state: "partial", missing: 2, assets: 98 } } },
    instance_complete: false, boundary: { snapshot_at: AT, sonara_version: "1.12.0" }, counts: { files: 98, bytes_total: 4096 }, pinned: false, protected_until: null, operation_id: null,
    verification: "uploaded", verified_at: null, restore_tested_at: null, legacy: false, note: null, error: null, created_by_id: IDS.me, created_at: AT, completed_at: AT, expires_at: null,
    copies: [
      { destination_id: IDS.builtin, destination_name: "This server", destination_kind: "builtin", encrypted: false, state: "stored", verify_level: null, verified_at: null, bytes_new: 4096, objects_new: 3, retain_until: null, error: null, created_at: AT },
    ],
    ...over,
  };
}

export function policy(over: Partial<VaultPolicy> = {}): VaultPolicy {
  return {
    ...emptyPolicy(), name: "Nightly", destination_ids: [IDS.builtin], id: IDS.policy, origin: "user", profile_key: null, destinations: [{ id: IDS.builtin, name: "This server" }],
    schedule_description: "Every day at 03:00 (UTC)", timezone: "UTC", next_run_at: "2026-12-12T03:00:00Z", state: {}, points: { total: 2, complete: 2 }, assessment: null,
    created_by_id: IDS.me, created_at: AT, updated_at: AT, ...over,
  };
}

export function destination(over: Partial<VaultDestination> = {}): VaultDestination {
  return {
    id: IDS.builtin, name: "This server", kind: "builtin", enabled: true, storage_location: null, prefix: null, encryption: "none", key: null, role_declared: "auto",
    role: "local_rollback", role_label: "Local rollback copy", role_source: "detected", role_reasons: ["on this server"], role_contradicted: false, failure_domain: {},
    capabilities: {}, capability_errors: {}, immutability: { level: "none", label: "Not protected from deletion", detail: "Sonara can delete these files.", offline: false, retain_days: null },
    immutable_days: null, quota_bytes: null, health: "ok", last_check_at: AT, last_error: null, usage: { stored_bytes: 4096, objects: 3, points: 2, quota_bytes: null }, empty: false,
    created_at: AT, updated_at: AT, ...over,
  };
}

export function alert(over: Partial<VaultAlert> = {}): VaultAlert {
  return { id: IDS.alert, kind: "backup_failed", severity: "critical", subject_type: "policy", subject_id: IDS.policy, message: "The backup of Nightly failed.", opened_at: AT, last_seen_at: AT, ...over };
}

export function overview(over: Partial<Overview> = {}): Overview {
  return {
    generated_at: AT, last_successful_backup: null, last_verified_point: null, last_restore_test: null, protected_recordings: { total: 0, protected: 0, protected_independent: 0 },
    unprotected_assets: 0, storage_usage: { stored_bytes: 0, object_count: 0, destinations: [] }, dedup_savings: { identical_content_bytes: 0, reused_bytes: null, bytes: 0 },
    recovery_points: { total: 0, by_status: {} }, recoverable_deleted_items: 0, destination_health: { by_health: {}, independent: 0, total: 0 },
    encryption: { keys_active: 0, keys_retired: 0, keys: [], destinations_encrypted: 0, destinations_total: 1, without_recovery_path: 0 },
    retention: { expiring_within_7_days: 0, pinned: 0, held: 0, last_run: null }, objectives: { by_status: { met: 0, at_risk: 0, missed: 0, unknown: 0 }, policies: [] },
    estimated_costs: null, warnings: { by_severity: {}, alerts: [] }, three_two_one: null, ...over,
  };
}

export function health(over: Partial<Health> = {}): Health {
  return {
    checked_at: AT, policies: [], destinations: [], alerts: [], alert_counts: {},
    categories: [
      { category: "database", label: "Database", status: "complete", policies: 1, opt_in: false, protected: true },
      { category: "audio", label: "Audio", status: "not_configured", policies: 0, opt_in: false, protected: false },
    ],
    unprotected_categories: ["audio"],
    unprotected_assets: { audio: { total: 10, unprotected: 10, no_copy: 10 }, video: { total: 0, unprotected: 0, no_copy: 0 }, artwork: { total: 0, unprotected: 0, no_copy: 0 }, total_unprotected: 10, independent_destinations: 0 },
    pitr: { status: "not_configured", message: "PostgreSQL archiving isn't set up.", archive_mode: "off", archive_target_set: false, archiver: null, sonara_feature: false },
    ...over,
  };
}

export function scheduleItem(over: Partial<ScheduleItem> = {}): ScheduleItem {
  return {
    policy_id: IDS.policy, policy_name: "Nightly", enabled: true, needs_review: false, mode: "daily", description: "Every day at 03:00 (UTC)", timezone: "UTC", jitter_s: 900, jitter_applied_s: 120,
    catch_up: true, next_runs: ["2026-12-12T03:00:00Z", "2026-12-13T03:00:00Z"], last_success_at: AT, overdue: false, expected_every_minutes: 1440, missed: 0, skipped: 0,
    last_skipped_at: null, last_skip_reason: null, last_run_at: AT, last_failure_at: null, ...over,
  };
}

export function usage(over: Partial<Usage> = {}): Usage {
  return { since: "2026-12", records: [], destinations: [], policies: [], estimate_notice: "Costs are estimates from the prices you set, not your provider’s bill.", ...over };
}

export function report(over: Partial<VaultReport> = {}): VaultReport {
  return { id: IDS.report, kind: "backup_summary", label: "Backup summary", period_start: "2026-11-24T00:00:00Z", period_end: "2026-12-01T00:00:00Z", origin: "manual", created_at: AT, data: {}, created_by_id: IDS.me, ...over };
}

export function operation(over: Partial<VaultOperation> = {}): VaultOperation {
  return {
    id: IDS.operation, kind: "tracks.purge", label: "Permanently deleting recordings", status: "protected", requirement: "required", origin: "request", actor_id: IDS.me,
    summary: "Delete 3 recordings", affected: { tracks: { count: 3 } }, point_id: null, snapshot_ids: [], protected_files: 3, override: null, error: null, pending: false, job_id: null,
    created_at: AT, finished_at: AT, ...over,
  };
}

export function vaultKey(over: Partial<VaultKey> = {}): VaultKey {
  return {
    key_id: "vk_0123456789ab", label: "Vault key", recipient: "age1qyqszqgpqyqszqgpqyqszqgpqyqszqgpqyqszqgpqyqszqgpqyqs3290gq", status: "active", created_at: AT, retired_at: null,
    kit_exported_at: null, passphrase_set_at: null, offline_recipients: [], recovery_paths: [], independent_recovery: false, destinations: [], rotation_job_id: null, ...over,
  };
}

export function vaultSettings(over: Partial<VaultSettings> = {}): VaultSettings {
  return {
    timezone: "UTC", max_concurrent_jobs: 1, operation_destination_id: null, operation_points_days: 30, operation_point_max_age_min: 60, protection: {}, recycle_bin_days: 30,
    recycle_bin_purge_files: false, revision_days: 365, revision_max_per_entity: 100, revision_window_min: 10, metadata_history_days: 0, notification_min_severity: "info",
    digest_frequency: "off", weekly_report: true, ...over,
  };
}

export function protectionRule(over: Partial<ProtectionRule> = {}): ProtectionRule {
  return { kind: "tracks.purge", label: "Permanently deleting recordings", protects: "media", default: "required", setting: null, policies: [], requirement: "required", source: "default", configurable: true, ...over };
}

export function protectionRules(items: ProtectionRule[] = [protectionRule()]): ProtectionRules {
  return { items, operation_destination_id: null, operation_points_days: 30, operation_point_max_age_min: 60 };
}

export function notificationPrefs(over: Partial<NotificationPrefs> = {}): NotificationPrefs {
  return {
    frequency: "instant", chosen_frequency: null, default_frequency: "instant", digests_available: false, min_severity: "info", chosen_min_severity: null, default_min_severity: "info",
    muted: false, always_sent: ["vault.protection_blocked", "vault.recovery_objective_violated"], digest_lines: [], last_digest_at: null, ...over,
  };
}
