/**
 * Sonara Vault (Phase 40), W2: recovery mode after an instance restore (`GET /vault/recovery-mode`, its checks and
 * the approval) and restore tests (`/vault/restore-tests`), from API.md, Vault, "Recovery mode" and "Restore tests";
 * server `services/vault/recovery_mode.py` and `restore_tests.py`.
 * Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import type { UUID } from "@/lib/api/types";
import { vaultKeys } from "./realtime";

const enc = encodeURIComponent;

// --- recovery mode ---------------------------------------------------------------------------------------------

export type StepStatus = "done" | "attention" | "pending" | "info" | "failed" | "skipped" | "not_available";

export interface CheckResult {
  status: string;
  message?: string;
  [key: string]: unknown;
}

export interface RecoveryStep {
  key: string;
  label: string;
  status: StepStatus | string;
  message: string;
  /** `caches`: what is rebuilt as it's needed. */
  items?: string[];
  /** `integrations` and `automation`: what waits for review. */
  counts?: Record<string, number>;
  /** `checks`: each database check. */
  results?: Record<string, CheckResult>;
  /** `playback`: each sample file. */
  files?: { audio_file_id: string; status: string; message?: string }[];
  checked_at?: string;
  [key: string]: unknown;
}

/** People with `vault.use` see only `active`; `vault.manage` sees the checklist. */
export interface RecoveryMode {
  active: boolean;
  point_id?: string | null;
  restored_at?: string | null;
  approved_by_id?: string | null;
  approved_at?: string | null;
  steps?: RecoveryStep[];
}

export const recoveryModeApi = {
  get: () => api.get<RecoveryMode>("/vault/recovery-mode"),
  checks: () => api.post<RecoveryMode>("/vault/recovery-mode/checks"),
  approve: () => api.post<RecoveryMode>("/vault/recovery-mode/approve", { confirm: true }),
};

export const recoveryModeKeys = {
  state: [...vaultKeys.all, "recovery-mode"] as const,
};

export const STEP_STATUS: Record<string, { label: string; tone: "good" | "warning" | "bad" | "neutral" }> = {
  done: { label: "Done", tone: "good" },
  attention: { label: "Needs attention", tone: "warning" },
  pending: { label: "Not done", tone: "neutral" },
  info: { label: "To review", tone: "neutral" },
  failed: { label: "Failed", tone: "bad" },
  skipped: { label: "Skipped", tone: "neutral" },
  not_available: { label: "Not checked", tone: "warning" },
  passed: { label: "Passed", tone: "good" },
  missing: { label: "Missing", tone: "bad" },
};

export function stepStatus(status: string): { label: string; tone: "good" | "warning" | "bad" | "neutral" } {
  return STEP_STATUS[status] ?? { label: status.replace(/_/g, " "), tone: "neutral" };
}

/** What waits while recovery mode is on, as the counts name it. */
export const COUNT_LABELS: Record<string, string> = {
  event_webhooks: "Event webhooks turned on",
  notification_webhooks: "Notification webhooks turned on",
  modules: "Modules turned on",
  storage_providers: "Storage providers",
  storage_locations_unhealthy: "Storage locations that aren’t healthy",
  held_deliveries: "Webhook deliveries waiting",
  deferred_notifications: "Notifications waiting to be sent outward",
  flow_workflows: "Flow workflows turned on",
  flow_executions_pending: "Flow runs waiting",
  downloads_queued: "Downloads waiting",
  backup_policies: "Backup policies turned on",
  scheduled_tasks_waiting: "Scheduled tasks waiting",
};

/** The database checks (`recovery_checks.CHECKS`, plus the restore test's own). */
export const CHECK_LABELS: Record<string, string> = {
  restore: "The backup restores",
  row_counts: "Rows restored",
  schema_at_head: "The database schema is current",
  foreign_keys: "References between tables hold",
  users_and_roles: "Accounts and roles",
  catalog: "The library catalog",
  playlist_references: "Playlist entries point at recordings",
  relationships: "Relationships between recordings",
  configuration: "Settings",
  amcheck: "Index integrity (amcheck)",
  key_available: "The encryption key opens the point",
  configuration_snapshot: "The configuration snapshot",
  media: "Media files",
};

export function checkLabel(name: string): string {
  return CHECK_LABELS[name] ?? name.replace(/_/g, " ");
}

/** Held while recovery mode is on, and released by the approval (API.md, Vault, "Recovery mode"). */
export const HELD = [
  "Only the essential scheduled tasks run (disk check, session cleanup, storage health, usage limits and module health); the others wait.",
  "Scheduled backups and Vault maintenance wait; nothing is removed from recovery points.",
  "Sonara Flow starts no runs.",
  "Downloads don’t start.",
  "Webhook and module deliveries wait.",
  "Notifications are kept in Sonara but not sent outward.",
] as const;

// --- restore tests ---------------------------------------------------------------------------------------------

export const TEST_SCOPES = ["metadata", "sample_media", "full"] as const;
export type TestScope = (typeof TEST_SCOPES)[number];

export const SCOPE_TEXT: Record<TestScope, { label: string; description: string }> = {
  metadata: { label: "Database and settings", description: "Restores the database into a temporary one and checks it; no media." },
  sample_media: { label: "Database and a sample of media", description: "Also restores 5 audio files, checks their SHA-256 and decodes them with FFmpeg." },
  full: { label: "Everything", description: "Also checks every audio file the point holds and decodes 5. It measures how long a whole restore takes, and can transfer a lot." },
};

export type TestStatus = "queued" | "running" | "passed" | "failed" | "not_available" | "cancelled";

export interface RestoreTest {
  id: UUID;
  point_id: UUID | null;
  policy_id: UUID | null;
  scope: TestScope | string;
  status: TestStatus | string;
  checks: Record<string, CheckResult>;
  media_sampled: number;
  media_ok: number;
  duration_s: number | null;
  report: RestoreTestReport;
  job_id: UUID | null;
  requested_by_id: UUID | null;
  created_at: string;
  finished_at: string | null;
}

export interface RestoreTestReport {
  duration_s?: number;
  throughput_bps?: number | null;
  bytes_restored?: number;
  destination_id?: string | null;
  scope?: string;
  database?: { revision_restored?: string | null; revision?: string | null; tables?: number; rows?: number };
  media?: { files?: number; restored?: number; missing?: number; mismatched?: number; decoded?: number; decode_failed?: number; decode?: string; bytes?: number };
  media_problems?: { audio_file_id?: string; problem?: string; message?: string }[];
  error?: string;
  /** `createdb`: the database role can't create the temporary database. */
  reason?: string;
  [key: string]: unknown;
}

export interface RestoreTestPage {
  items: RestoreTest[];
  next_cursor: string | null;
}

export const restoreTestsApi = {
  list: (status: string | null, cursor?: string | null) =>
    api.get<RestoreTestPage>("/vault/restore-tests", { query: { status: status ?? undefined, cursor: cursor ?? undefined, limit: 30 } }),
  get: (id: UUID) => api.get<RestoreTest>(`/vault/restore-tests/${enc(id)}`),
  start: (pointId: UUID, scope: TestScope) => api.post<{ test: RestoreTest; job_id: UUID }>("/vault/restore-tests", { point_id: pointId, scope }),
};

export const restoreTestKeys = {
  all: [...vaultKeys.all, "restore-tests"] as const,
  list: (status: string | null) => [...vaultKeys.all, "restore-tests", "list", status] as const,
  one: (id: UUID) => [...vaultKeys.all, "restore-tests", id] as const,
};

export const TEST_STATUS: Record<string, { label: string; tone: "good" | "warning" | "bad" | "neutral" }> = {
  queued: { label: "Queued", tone: "neutral" },
  running: { label: "Running", tone: "neutral" },
  passed: { label: "Passed", tone: "good" },
  failed: { label: "Failed", tone: "bad" },
  not_available: { label: "Couldn’t run here", tone: "warning" },
  cancelled: { label: "Cancelled", tone: "neutral" },
};

export function testStatus(status: string): { label: string; tone: "good" | "warning" | "bad" | "neutral" } {
  return TEST_STATUS[status] ?? { label: status.replace(/_/g, " "), tone: "neutral" };
}

export function testRunning(status: string): boolean {
  return status === "queued" || status === "running";
}

/** Why starting a test was refused (409 reasons). */
export function testRefusal(reason: string | null): string | null {
  switch (reason) {
    case "no_database":
      return "This recovery point holds no database, so there is nothing to test-restore.";
    case "point_not_stored":
      return "Only stored recovery points can be tested.";
    case "no_copy":
      return "No destination holds a stored copy of this recovery point.";
    default:
      return null;
  }
}

/** Bytes per second as "12.4 MB/s". */
export function throughputText(bps: number | null | undefined, formatBytes: (n: number) => string): string | null {
  if (bps === null || bps === undefined || !Number.isFinite(bps) || bps <= 0) return null;
  return `${formatBytes(bps)}/s`;
}
