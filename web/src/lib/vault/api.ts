/**
 * Sonara Vault (Phase 40): the `/api/v1/vault` calls the operations pages make (W1) and their query keys. Every key
 * sits under a root in `vaultKeys` (`./realtime.ts`), so the `vault.job`, `vault.point` and `vault.alert` events
 * refresh them. The recovery kit is fetched with a plain call and never through React Query (nothing keeps it).
 * Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import type { UUID } from "@/lib/api/types";
import { vaultKeys } from "./realtime";
import type {
  Assessment,
  Assignment,
  AssignmentTarget,
  BackupPreview,
  BackupRequest,
  CursorPage,
  DestinationCreate,
  DestinationPatch,
  DestinationTest,
  Health,
  JobAccepted,
  JobKind,
  JobStatus,
  NotificationPrefs,
  OfficialProfile,
  OperationFilters,
  Overview,
  PointFilters,
  PolicyFields,
  PolicyImportReview,
  ProtectionRules,
  ProtectionTarget,
  RecoveryKit,
  RecoveryPoint,
  ReportBrief,
  ReportKind,
  Requirement,
  RetentionPreview,
  RollbackPreview,
  RollbackResult,
  ScheduleItem,
  Usage,
  VaultDestination,
  VaultJob,
  VaultKey,
  VaultOperation,
  VaultPolicy,
  VaultReport,
  VaultSettings,
  Verification,
  VerifyLevel,
} from "./types";

export { vaultKeys };

export interface JobFilters {
  kind?: JobKind;
  status?: JobStatus;
  active?: boolean;
  policy_id?: UUID;
  point_id?: UUID;
  limit?: number;
  cursor?: string;
}

/** The operations pages' query keys, each under one of `vaultKeys`' roots. */
export const opsKeys = {
  overview: vaultKeys.overview,
  health: vaultKeys.health,
  jobList: (filters: Omit<JobFilters, "cursor">) => [...vaultKeys.jobs, "list", filters] as const,
  pointList: (filters: Omit<PointFilters, "cursor">) => [...vaultKeys.points, "list", filters] as const,
  point: vaultKeys.point,
  verifications: (pointId: string) => [...vaultKeys.point(pointId), "verifications"] as const,
  /** Under the points root: a new or removed point changes what retention keeps. */
  retention: (policyId: string | null) => [...vaultKeys.points, "retention", policyId ?? "all"] as const,
  policies: ["vault", "policies"] as const,
  policy: (id: string) => ["vault", "policies", id] as const,
  profiles: ["vault", "policies", "profiles"] as const,
  assignments: (policyId: string | null) => ["vault", "policies", "assignments", policyId ?? "all"] as const,
  destinations: ["vault", "destinations"] as const,
  schedule: ["vault", "schedule"] as const,
  usage: (months: number) => ["vault", "usage", months] as const,
  reports: (kind: ReportKind | null) => ["vault", "reports", "list", kind ?? "all"] as const,
  report: (id: string) => ["vault", "reports", id] as const,
  operations: (filters: Omit<OperationFilters, "cursor">) => ["vault", "operations", "list", filters] as const,
  operation: (id: string) => ["vault", "operations", id] as const,
  rollback: (id: string) => ["vault", "operations", id, "rollback"] as const,
  keys: ["vault", "keys"] as const,
  settings: ["vault", "settings"] as const,
  protection: ["vault", "protection"] as const,
  notifications: ["vault", "notifications"] as const,
};

const enc = encodeURIComponent;

export const vaultApi = {
  // overview and health
  overview: () => api.get<Overview>("/vault/overview"),
  health: () => api.get<Health>("/vault/health"),

  // jobs
  jobs: (filters: JobFilters = {}) => api.get<CursorPage<VaultJob>>("/vault/jobs", { query: { ...filters } }),
  job: (id: string) => api.get<VaultJob>(`/vault/jobs/${enc(id)}`),
  cancelJob: (id: string) => api.post<VaultJob>(`/vault/jobs/${enc(id)}/cancel`),
  pauseJob: (id: string) => api.post<VaultJob>(`/vault/jobs/${enc(id)}/pause`),
  resumeJob: (id: string) => api.post<VaultJob>(`/vault/jobs/${enc(id)}/resume`),

  // backups and recovery points
  backUp: (body: BackupRequest) => api.post<JobAccepted>("/vault/backups", body),
  previewBackup: (body: BackupRequest) => api.post<BackupPreview>("/vault/backups/preview", body),
  points: (filters: PointFilters = {}) => api.get<CursorPage<RecoveryPoint>>("/vault/recovery-points", { query: { ...filters } }),
  point: (id: string) => api.get<RecoveryPoint>(`/vault/recovery-points/${enc(id)}`),
  pin: (id: string) => api.post<RecoveryPoint>(`/vault/recovery-points/${enc(id)}/pin`),
  unpin: (id: string) => api.post<RecoveryPoint>(`/vault/recovery-points/${enc(id)}/unpin`),
  setNote: (id: string, note: string) => api.patch<RecoveryPoint>(`/vault/recovery-points/${enc(id)}`, { note }),
  verify: (id: string, level: VerifyLevel, destinationId: string | null = null) =>
    api.post<JobAccepted>(`/vault/recovery-points/${enc(id)}/verify`, { level, destination_id: destinationId }),
  verifications: (pointId: string) => api.get<CursorPage<Verification>>("/vault/verifications", { query: { point_id: pointId, limit: 20 } }),
  retentionPreview: (policyId: string | null) => api.post<RetentionPreview>("/vault/retention/preview", policyId ? { policy_id: policyId } : {}),
  /** The legacy alias: only earlier database backups can be deleted this way (Vault points answer 409 `vault_point`). */
  deleteLegacy: (id: string) => api.delete<void>(`/admin/backups/${enc(id)}`),

  // policies
  policies: () => api.get<{ items: VaultPolicy[] }>("/vault/policies"),
  policy: (id: string) => api.get<VaultPolicy>(`/vault/policies/${enc(id)}`),
  createPolicy: (body: Partial<PolicyFields>) => api.post<VaultPolicy>("/vault/policies", body),
  updatePolicy: (id: string, body: Partial<PolicyFields>) => api.patch<VaultPolicy>(`/vault/policies/${enc(id)}`, body),
  deletePolicy: (id: string) => api.delete<{ points_kept: number }>(`/vault/policies/${enc(id)}`, { query: { confirm: true } }),
  assess: (destinationIds: string[], target: ProtectionTarget) => api.post<Assessment>("/vault/policies/assess", { destination_ids: destinationIds, protection_target: target }),
  exportPolicy: (id: string) => api.get<{ kind: "backup_policy"; content: Record<string, unknown> }>(`/vault/policies/${enc(id)}/export`),
  importPolicy: (content: unknown, name?: string) => api.post<{ policy: VaultPolicy; review: PolicyImportReview }>("/vault/policies/import", { content, ...(name ? { name } : {}) }),
  profiles: () => api.get<{ items: OfficialProfile[] }>("/vault/profiles"),
  useProfile: (key: string, body: { destination_ids: string[]; name?: string; enabled?: boolean }) => api.post<VaultPolicy>(`/vault/profiles/${enc(key)}/use`, body),
  assignments: (policyId: string | null) => api.get<{ items: Assignment[] }>("/vault/assignments", { query: { policy_id: policyId ?? undefined } }),
  createAssignment: (body: { policy_id: string; target_kind: AssignmentTarget; target_id: string | null; required: boolean }) => api.post<Assignment>("/vault/assignments", body),
  updateAssignment: (id: string, required: boolean) => api.patch<Assignment>(`/vault/assignments/${enc(id)}`, { required }),
  deleteAssignment: (id: string) => api.delete<void>(`/vault/assignments/${enc(id)}`),

  // destinations
  destinations: () => api.get<{ items: VaultDestination[] }>("/vault/destinations"),
  createDestination: (body: DestinationCreate) =>
    api.post<{ destination: VaultDestination; adopted: { found: number; registered: number; copies: number; unreadable: number } | { error: string } | null }>("/vault/destinations", body),
  updateDestination: (id: string, body: DestinationPatch) => api.patch<VaultDestination>(`/vault/destinations/${enc(id)}`, body),
  testDestination: (id: string) => api.post<DestinationTest>(`/vault/destinations/${enc(id)}/test`),
  forgetDestination: (id: string) => api.delete<{ removed: { copies_forgotten: number; objects_forgotten: number } }>(`/vault/destinations/${enc(id)}`, { query: { forget: true } }),
  deleteDestination: (id: string) => api.delete<{ removed: unknown }>(`/vault/destinations/${enc(id)}`),

  // schedule and usage
  schedule: (runs = 3) => api.get<{ items: ScheduleItem[] }>("/vault/schedule", { query: { runs } }),
  usage: (months: number) => api.get<Usage>("/vault/usage", { query: { months } }),

  // reports
  reports: (kind: ReportKind | null, cursor?: string) => api.get<CursorPage<ReportBrief>>("/vault/reports", { query: { kind: kind ?? undefined, cursor, limit: 25 } }),
  report: (id: string) => api.get<VaultReport>(`/vault/reports/${enc(id)}`),
  createReport: (body: { kind: ReportKind; period_start?: string; period_end?: string }) => api.post<VaultReport>("/vault/reports", body),

  // protected operations
  operations: (filters: OperationFilters = {}) => api.get<CursorPage<VaultOperation>>("/vault/operations", { query: { ...filters } }),
  operation: (id: string) => api.get<VaultOperation>(`/vault/operations/${enc(id)}`),
  override: (id: string, reason: string) => api.post<VaultOperation>(`/vault/operations/${enc(id)}/override`, { reason }),
  rollbackPreview: (id: string) => api.get<RollbackPreview>(`/vault/operations/${enc(id)}/rollback`),
  rollback: (id: string) => api.post<RollbackResult>(`/vault/operations/${enc(id)}/rollback`, { confirm: true }),

  // keys
  keys: () => api.get<{ items: VaultKey[]; offline_key_hint: string }>("/vault/keys"),
  createKey: (label: string) => api.post<VaultKey>("/vault/keys", { label }),
  /** The recovery kit, answered once: hand it straight to a download and keep nothing. */
  recoveryKit: (keyId: string, currentPassword: string) => api.post<RecoveryKit>(`/vault/keys/${enc(keyId)}/kit`, { confirm: true, current_password: currentPassword }),
  setPassphrase: (keyId: string, passphrase: string) => api.put<VaultKey>(`/vault/keys/${enc(keyId)}/passphrase`, { passphrase }),
  addRecipient: (keyId: string, recipient: string, label: string) => api.post<VaultKey>(`/vault/keys/${enc(keyId)}/recipients`, { recipient, label }),
  removeRecipient: (keyId: string, recipient: string) => api.delete<VaultKey>(`/vault/keys/${enc(keyId)}/recipients`, { query: { recipient } }),
  rotateKey: (keyId: string) => api.post<JobAccepted>(`/vault/keys/${enc(keyId)}/rotate`),

  // settings
  settings: () => api.get<VaultSettings>("/vault/settings"),
  saveSettings: (body: VaultSettings) => api.put<VaultSettings>("/vault/settings", body),
  protection: () => api.get<ProtectionRules>("/vault/protection"),
  saveProtection: (requirements: Record<string, Requirement | null>) => api.put<ProtectionRules>("/vault/protection", { requirements }),
  notifications: () => api.get<NotificationPrefs>("/vault/notifications"),
  saveNotifications: (body: { frequency?: NotificationPrefs["frequency"] | null; min_severity?: NotificationPrefs["min_severity"] | null }) => api.put<NotificationPrefs>("/vault/notifications", body),
};
