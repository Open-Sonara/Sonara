/**
 * Sonara Quality (Phase 36), QL: a recording's assets (which file plays, the previous ones and their backups),
 * choosing the preferred asset, upgrades and rollbacks in progress, and the Backup Manager. Shapes follow the server's
 * `schemas/quality_lifecycle.py`; nothing here carries a path, an object key or a URL. Not desktop-synced; no
 * `next/*` imports.
 */
import { api } from "@/lib/api/client";
import type { Permission, User, UUID } from "@/lib/api/types";
import { hasPermission } from "@/lib/auth/permissions";
import { qualityKeys, qualityQuery } from "./api";
import type { AudioFileStatus, IntegrityLevel, IntegrityStatus, QualityJob, QualityJobAccepted, QualityJobStep, QualitySummary, QualityWaitingFor } from "./types";

const enc = encodeURIComponent;

// --- vocabularies ----------------------------------------------------------------------------------------------

export const BACKUP_STATES = ["creating", "verified", "failed", "restoring", "restored", "expired", "deleted"] as const;
export type BackupState = (typeof BACKUP_STATES)[number];

export const BACKUP_REASONS = ["upgrade", "manual", "rollback_safety", "corruption_recovery"] as const;
export type BackupReason = (typeof BACKUP_REASONS)[number];

export const REPLACEMENT_STRATEGIES = ["keep_both", "replace_with_backup", "replace_after_retention", "manual_cleanup", "never_replace", "replace_without_backup"] as const;
export type ReplacementStrategy = (typeof REPLACEMENT_STRATEGIES)[number];

// --- shapes ----------------------------------------------------------------------------------------------------

export interface AssetRoot {
  id: UUID;
  name: string;
  read_only: boolean;
}

/** Another stored copy of an asset (a replica, an archive or a backup). Its location only for people who manage Quality or Storage. */
export interface AssetCopy {
  id: UUID;
  location_id: UUID | null;
  location_name: string | null;
  role: string;
  state: string;
  verify_ok: boolean | null;
  verified_at: string | null;
  protected: boolean;
  retain_until: string | null;
}

/** A backup of a replaced (or manually backed-up) asset. */
export interface QualityBackup {
  id: UUID;
  audio_file_id: UUID | null;
  track_id: UUID | null;
  track_title: string | null;
  replacement_audio_file_id: UUID | null;
  location_id: UUID | null;
  /** For a Vault-backed backup, the Vault destination's name. */
  location_name: string | null;
  /**
   * Phase 40: an object Sonara Vault already holds stands in for the copy (no bytes of its own, outside Quality's
   * quota). Deleting the backup removes only Quality's record; Vault's retention decides when the object goes.
   */
  vault_backed: boolean;
  state: BackupState;
  protection: "protected" | "standard";
  /** Protected right now (within its retention). Enforced by Sonara, not by a provider's object lock. */
  protected: boolean;
  /** Null: kept indefinitely. */
  retain_until: string | null;
  reason: BackupReason;
  policy: { strategy?: string; retention?: string; days?: number; keep_versions?: number; original?: boolean; reused_copy?: boolean };
  size_bytes: number | null;
  source_sha256: string | null;
  backup_sha256: string | null;
  verified_at: string | null;
  verify_ok: boolean | null;
  /** On the library's own disk: handy for a rollback, no protection against a disk failure. */
  same_device: boolean;
  original_tier: string | null;
  original_quality: QualitySummary;
  created_at: string;
  updated_at: string;
  restored_at: string | null;
  deleted_at: string | null;
  created_by_id: UUID | null;
  job_id: UUID | null;
  /** Its copy can be read now. */
  reachable: boolean;
}

/** One asset (`audio_files` row) of a recording. */
export interface QualityAsset {
  id: UUID;
  track_id: UUID | null;
  status: AudioFileStatus;
  status_detail: string | null;
  /** Pinned as the preferred file. */
  preferred: boolean;
  /** The file playback uses now. */
  primary: boolean;
  superseded_by_id: UUID | null;
  codec: string | null;
  container: string | null;
  bitrate_kbps: number | null;
  sample_rate_hz: number | null;
  bit_depth: number | null;
  channels: number | null;
  duration_ms: number | null;
  size_bytes: number | null;
  lossless: boolean | null;
  integrity_status: IntegrityStatus | null;
  integrity_level: IntegrityLevel | null;
  integrity_checked_at: string | null;
  authenticity: string | null;
  source: string | null;
  summary: QualitySummary;
  library_root: AssetRoot | null;
  acquired_at: string | null;
  created_at: string;
  copies: AssetCopy[];
  backups: QualityBackup[];
}

/** `GET /tracks/{id}/audio-files`. */
export interface TrackAssets {
  track_id: UUID;
  preferred_audio_file_id: UUID | null;
  primary_audio_file_id: UUID | null;
  items: QualityAsset[];
  /** The recording's upgrade or rollback in progress. */
  active_jobs: QualityJob[];
}

export interface PreferredResult {
  track_id: UUID;
  preferred_audio_file_id: UUID | null;
  primary_audio_file_id: UUID | null;
}

export interface RollbackPreview {
  track_id: UUID;
  restore_audio_file_id: UUID;
  current_audio_file_id: UUID | null;
  backup_id: UUID | null;
  backup_state: BackupState | null;
  reachable: boolean;
  needs_restore: boolean;
  already_preferred: boolean;
  busy_job_id: UUID | null;
  before: QualitySummary | null;
  after: QualitySummary | null;
}

export interface RollbackRequest {
  backup_id?: UUID;
  audio_file_id?: UUID;
  /** Back up and retire the current file too (it stays an asset otherwise). */
  retire_current?: boolean;
}

export interface BackupPage {
  items: QualityBackup[];
  next_cursor: string | null;
}

export interface BackupListParams {
  state?: BackupState;
  track_id?: UUID;
  limit?: number;
  cursor?: string;
}

export interface BackupSummary {
  states: Partial<Record<BackupState, number>>;
  used_bytes: number;
  quota_bytes: number | null;
  /** A Storage routing rule sends "audio backups" somewhere. */
  configured: boolean;
  maintenance_enabled: boolean;
  automatic_cleanup: boolean;
  cleanup_confirm_over: number;
}

export interface CleanupFilters {
  expired_only?: boolean;
  include_failed?: boolean;
  track_id?: UUID;
  location_id?: UUID;
  reason?: BackupReason;
  older_than_days?: number;
}

/** A ready `backup_cleanup` preview's result. */
export interface CleanupPlan {
  backup_ids: UUID[];
  count: number;
  bytes: number;
  kept: { backup_id: UUID; reasons: string[] }[];
  kept_count: number;
  large: boolean;
  confirm_over: number;
  filters: CleanupFilters;
}

// --- client ----------------------------------------------------------------------------------------------------

export const lifecycleKeys = {
  /** Under the recording's key, so the real-time handler's refreshes reach it. */
  assets: (trackId: UUID) => [...qualityKeys.track(trackId), "assets"] as const,
  rollbackPreview: (trackId: UUID, params: { backup_id?: UUID; audio_file_id?: UUID }) => [...qualityKeys.track(trackId), "rollback-preview", params] as const,
  backups: (params: Omit<BackupListParams, "cursor">) => [...qualityKeys.backups, "list", params] as const,
  backupSummary: [...qualityKeys.backups, "summary"] as const,
};

export const lifecycleApi = {
  trackAssets: (trackId: UUID, includeRetired = true) => api.get<TrackAssets>(`/tracks/${enc(trackId)}/audio-files${qualityQuery({ include_retired: includeRetired })}`),
  /** Null clears the pin (the ranking decides). */
  setPreferred: (trackId: UUID, audioFileId: UUID | null) => api.put<PreferredResult>(`/tracks/${enc(trackId)}/preferred-audio-file`, { audio_file_id: audioFileId }),
  /** Cancel a candidate's upgrade (what it started is undone). */
  cancelUpgrade: (candidateId: UUID) => api.post<QualityJob>(`/quality/upgrades/${enc(candidateId)}/cancel`),
  rollbackPreview: (trackId: UUID, params: { backup_id?: UUID; audio_file_id?: UUID } = {}) =>
    api.get<RollbackPreview>(`/tracks/${enc(trackId)}/quality/rollback-preview${qualityQuery(params)}`),
  rollback: (trackId: UUID, body: RollbackRequest = {}) => api.post<QualityJobAccepted>(`/tracks/${enc(trackId)}/quality/rollback`, body),
  backups: (params: BackupListParams = {}) => api.get<BackupPage>(`/quality/backups${qualityQuery(params)}`),
  backupSummary: () => api.get<BackupSummary>("/quality/backups/summary"),
  backup: (id: UUID) => api.get<QualityBackup>(`/quality/backups/${enc(id)}`),
  verifyBackup: (id: UUID) => api.post<QualityJobAccepted>(`/quality/backups/${enc(id)}/verify`),
  restoreBackup: (id: UUID) => api.post<QualityJobAccepted>(`/quality/backups/${enc(id)}/restore`),
  /** The replaced file can't be restored afterwards. */
  deleteBackup: (id: UUID) => api.delete<void>(`/quality/backups/${enc(id)}${qualityQuery({ confirm: true })}`),
  cleanupPreview: (filters: CleanupFilters = {}) => api.post<QualityJobAccepted>("/quality/backups/cleanup-preview", { filters }),
  /** Carry out a ready preview; one of more than `cleanup_confirm_over` backups needs an administrator and `confirmLarge`. */
  cleanupConfirm: (jobId: UUID, confirmLarge = false) => api.post<QualityJobAccepted>("/quality/backups/cleanup-confirm", { job_id: jobId, confirm_large: confirmLarge }),
};

// --- labels and rules ------------------------------------------------------------------------------------------

export const BACKUP_STATE_LABELS: Record<BackupState, string> = {
  creating: "Being made",
  verified: "Verified",
  failed: "Failed its check",
  restoring: "Being restored",
  restored: "Restored",
  expired: "Expired",
  deleted: "Deleted",
};

export type BackupTone = "good" | "warning" | "bad" | "neutral";

export function backupTone(state: BackupState): BackupTone {
  if (state === "verified" || state === "restored") return "good";
  if (state === "failed") return "bad";
  if (state === "expired") return "warning";
  return "neutral";
}

export const BACKUP_REASON_LABELS: Record<BackupReason, string> = {
  upgrade: "Replaced by an upgrade",
  manual: "Backed up by hand",
  rollback_safety: "Replaced by a restore",
  corruption_recovery: "Kept while recovering a damaged file",
};

export const STRATEGY_LABELS: Record<ReplacementStrategy, string> = {
  keep_both: "Keep both",
  replace_with_backup: "Replace with backup",
  replace_after_retention: "Replace after retention",
  manual_cleanup: "Replace, clean up by hand",
  never_replace: "Never replace",
  replace_without_backup: "Replace without backup",
};

/** Why a cleanup keeps a backup (the server's `backups.keep_reasons`). */
export const KEEP_REASON_LABELS: Record<string, string> = {
  in_use: "Being made or restored",
  protected: "Protected within its retention",
  replacement_unavailable: "The file that replaced it isn’t in the library",
  replacement_failed_integrity: "The file that replaced it failed its integrity check",
  only_copy: "It’s the recording’s only copy",
  original_preserved: "The recording’s original file is preserved",
  keep_versions: "Kept as one of the newest versions",
  track_busy: "An upgrade or restore of the recording is in progress",
  storage_unavailable: "Its storage couldn’t be reached",
};

export function keepReasonLabel(reason: string): string {
  return KEEP_REASON_LABELS[reason] ?? reason.replace(/_/g, " ");
}

const STEP_LABELS: Partial<Record<QualityJobStep, string>> = {
  validating: "Checking the request",
  acquiring: "Downloading the better file",
  staged: "Downloaded, checking it next",
  verifying: "Checking the new file’s integrity",
  analyzing: "Analysing the new file",
  matching: "Checking it’s the same recording",
  comparing: "Comparing it with the current file",
  awaiting_approval: "Waiting for approval",
  backing_up: "Backing up the current file",
  registering: "Adding the new file to the library",
  switching: "Switching to the new file",
  confirming: "Checking the new file plays",
  refreshing: "Updating variants and copies",
  restoring: "Restoring the previous file",
  finishing: "Finishing",
  undoing: "Undoing the changes",
};

const WAITING_LABELS: Record<QualityWaitingFor, string> = {
  approval: "Waiting for someone to approve the new file",
  backup_location: "Waiting for a backup location (Storage → Rules, “Audio backups”)",
  backup_capacity: "Waiting for room on the backup location",
  storage: "Waiting for storage to be reachable again",
  window: "Waiting for the quality window",
  budget: "Waiting for the download limit",
  acquisition: "Downloading the better file",
};

/** What a running, waiting or finished upgrade or rollback is doing, in a few words. */
export function jobStatusText(job: Pick<QualityJob, "kind" | "state" | "step" | "waiting_for" | "error">): string {
  if (job.state === "waiting" && job.waiting_for) return WAITING_LABELS[job.waiting_for];
  if (job.state === "failed") return job.error ?? (job.kind === "rollback" ? "The restore didn’t finish." : "The upgrade didn’t finish.");
  if (job.state === "cancelled") return "Cancelled";
  if (job.state === "completed") return job.kind === "rollback" ? "Previous file restored" : "Upgrade finished";
  if (job.state === "paused" || job.state === "pausing") return "Paused";
  if (job.state === "queued" && !job.step) return "Waiting for a worker";
  return (job.step && STEP_LABELS[job.step]) ?? "Working";
}

const UPGRADE_ORDER: readonly QualityJobStep[] = ["validating", "acquiring", "staged", "verifying", "analyzing", "matching", "comparing", "awaiting_approval", "backing_up", "registering", "switching", "confirming", "refreshing", "finishing"];
const ROLLBACK_ORDER: readonly QualityJobStep[] = ["validating", "restoring", "switching", "refreshing", "finishing"];

/** How far an upgrade or rollback got (0–100), from its step; null when it isn't one or hasn't started. */
export function jobPercent(job: Pick<QualityJob, "kind" | "state" | "step">): number | null {
  if (job.state === "completed") return 100;
  const order = job.kind === "rollback" ? ROLLBACK_ORDER : job.kind === "upgrade" ? UPGRADE_ORDER : null;
  if (!order || !job.step) return null;
  const index = order.indexOf(job.step);
  if (index < 0) return null;
  return Math.round((index / order.length) * 100);
}

/** An upgrade may be cancelled until it switched files (then the previous file is restored instead). */
export function canCancelUpgrade(job: Pick<QualityJob, "kind" | "state" | "step" | "candidate_id">): boolean {
  if (job.kind !== "upgrade" || !job.candidate_id) return false;
  if (!["queued", "running", "pausing", "paused", "waiting"].includes(job.state)) return false;
  return !["confirming", "refreshing", "finishing"].includes(job.step ?? "");
}

function khz(hz: number): string {
  const value = hz / 1000;
  return `${Number.isInteger(value) ? value : value.toFixed(1)} kHz`;
}

/** A short technical description: "FLAC · 24-bit · 96 kHz", "MP3 · 320 kbps". */
export function formatOf(value: QualitySummary | Pick<QualityAsset, "codec" | "bitrate_kbps" | "sample_rate_hz" | "bit_depth" | "lossless"> | null | undefined): string {
  if (!value) return "Unknown format";
  const parts: string[] = [];
  if (value.codec) parts.push(value.codec.toUpperCase());
  if (value.lossless) {
    if (value.bit_depth) parts.push(`${value.bit_depth}-bit`);
    if (value.sample_rate_hz) parts.push(khz(value.sample_rate_hz));
  } else if (value.bitrate_kbps) {
    parts.push(`${value.bitrate_kbps} kbps`);
  } else if (value.sample_rate_hz) {
    parts.push(khz(value.sample_rate_hz));
  }
  return parts.length ? parts.join(" · ") : "Unknown format";
}

/** The backup a retired asset comes back from: its newest verified (or expired, not deleted) one that passed its checks. */
export function restorableBackup(asset: Pick<QualityAsset, "backups">): QualityBackup | null {
  return asset.backups.find((b) => (b.state === "verified" || b.state === "expired") && b.verify_ok !== false) ?? null;
}

export type AssetRole = "playing" | "available" | "previous" | "trashed" | "missing";

/** How an asset relates to the recording now. */
export function assetRole(asset: Pick<QualityAsset, "primary" | "status">): AssetRole {
  if (asset.status === "trashed") return "trashed";
  if (asset.primary) return "playing";
  if (asset.status === "retired") return "previous";
  if (asset.status === "present") return "available";
  return "missing";
}

export const ASSET_ROLE_LABELS: Record<AssetRole, string> = {
  playing: "Playing now",
  available: "Another version",
  previous: "Previous file",
  trashed: "In the recycle bin",
  missing: "Missing",
};

type WithPermissions = Pick<User, "permissions"> | null | undefined;

function can(user: WithPermissions, permission: Permission): boolean {
  return hasPermission(user, permission);
}

/** "Make preferred": a present asset that isn't playing now, for people who manage quality. */
export function canMakePreferred(asset: Pick<QualityAsset, "primary" | "status">, user: WithPermissions, busy = false): boolean {
  return can(user, "quality.manage") && !busy && asset.status === "present" && !asset.primary;
}

/** "Restore": a previous (retired) asset with a backup to restore it from, or another version still in the library. */
export function canRestore(asset: Pick<QualityAsset, "primary" | "status" | "backups">, user: WithPermissions, busy = false): boolean {
  if (!can(user, "quality.manage") || busy || asset.primary) return false;
  return asset.status === "retired" && restorableBackup(asset) !== null;
}

/** Whether someone may delete a backup now (and why not). */
export function backupDeletion(backup: Pick<QualityBackup, "state" | "protected">, user: WithPermissions): { allowed: boolean; reason: string | null } {
  if (!can(user, "quality.manage")) return { allowed: false, reason: "Deleting backups needs the “Manage quality” permission." };
  if (backup.state === "deleted") return { allowed: false, reason: "Already deleted." };
  if (backup.state === "creating" || backup.state === "restoring") return { allowed: false, reason: "It’s in use right now." };
  if (backup.protected && !can(user, "system.manage")) return { allowed: false, reason: "It’s protected within its retention: only an administrator can delete it now." };
  return { allowed: true, reason: null };
}

/** Whether someone sees which storage location holds a copy or a backup (the server sends it to the same people). */
export function seesLocations(user: WithPermissions): boolean {
  return can(user, "quality.manage") || can(user, "storage.manage");
}

/**
 * Where a backup is, in words: its location for people who see locations ("removed" when it's gone), else nothing.
 * A Vault-backed backup is held by Sonara Vault (on the destination's name, for people who see locations).
 */
export function backupPlace(backup: Pick<QualityBackup, "location_name" | "vault_backed">, user: WithPermissions): string | null {
  if (backup.vault_backed) return seesLocations(user) && backup.location_name ? `Held by Sonara Vault on ${backup.location_name}` : "Held by Sonara Vault";
  if (!seesLocations(user)) return null;
  return backup.location_name ? `On ${backup.location_name}` : "Its location was removed";
}

/** What deleting a backup does, in words (a Vault-backed one only loses Quality's record). */
export function backupDeletionText(backup: Pick<QualityBackup, "track_title" | "location_name" | "vault_backed">, quality: string): string {
  const what = `The backup of “${backup.track_title ?? "this recording"}”${quality ? ` (${quality})` : ""}`;
  if (backup.vault_backed) {
    return `${what} is removed from Quality only: Sonara Vault${backup.location_name ? ` on ${backup.location_name}` : ""} keeps its copy until Vault’s retention removes it. Quality can’t restore the file from this backup afterwards.`;
  }
  return `${what} is deleted from ${backup.location_name ?? "its location"}. The file it holds can’t be restored afterwards.`;
}

/** Whether a backup can restore its file now. */
export function backupRestorable(backup: Pick<QualityBackup, "state" | "verify_ok" | "reachable" | "track_id">): boolean {
  return backup.track_id !== null && (backup.state === "verified" || backup.state === "expired") && backup.verify_ok !== false && backup.reachable;
}

/** How long a backup is kept, in words. */
export function retentionText(backup: Pick<QualityBackup, "state" | "protected" | "protection" | "retain_until" | "policy">, now: Date = new Date(), format: (iso: string) => string = (iso) => iso.slice(0, 10)): string {
  if (backup.state === "deleted") return "Deleted";
  if (backup.state === "expired") return "Expired: a cleanup may delete it";
  if (backup.retain_until) {
    const until = format(backup.retain_until);
    if (new Date(backup.retain_until).getTime() <= now.getTime()) return "Retention ended";
    return backup.protection === "protected" ? `Protected until ${until}` : `Kept until ${until}`;
  }
  if (backup.policy.keep_versions) return backup.policy.keep_versions === 1 ? "Kept while it’s the newest backup" : `Kept while it’s one of the ${backup.policy.keep_versions} newest backups`;
  if (backup.policy.original) return "The original file: kept until deleted by hand";
  return backup.protection === "protected" ? "Protected indefinitely" : "Kept until deleted by hand";
}

/** A ready cleanup preview's plan (null while it runs, or when it didn't finish). */
export function cleanupPlanOf(job: Pick<QualityJob, "state" | "result"> | null | undefined): CleanupPlan | null {
  if (!job || job.state !== "ready") return null;
  const result = job.result as Partial<CleanupPlan>;
  if (!Array.isArray(result.backup_ids)) return null;
  return {
    backup_ids: result.backup_ids,
    count: result.count ?? result.backup_ids.length,
    bytes: result.bytes ?? 0,
    kept: Array.isArray(result.kept) ? result.kept : [],
    kept_count: result.kept_count ?? 0,
    large: Boolean(result.large),
    confirm_over: result.confirm_over ?? 0,
    filters: result.filters ?? {},
  };
}

/** Kept backups counted per reason (a backup can have several). */
export function keptByReason(plan: Pick<CleanupPlan, "kept">): [string, number][] {
  const counts = new Map<string, number>();
  for (const item of plan.kept) for (const reason of item.reasons) counts.set(reason, (counts.get(reason) ?? 0) + 1);
  return [...counts.entries()].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]));
}

/** Whether confirming this plan needs an administrator's explicit large-cleanup confirmation, and whether this person can give it. */
export function cleanupConfirmation(plan: Pick<CleanupPlan, "large" | "count">, user: WithPermissions): { needsLarge: boolean; allowed: boolean } {
  if (!can(user, "quality.manage") || plan.count === 0) return { needsLarge: plan.large, allowed: false };
  if (!plan.large) return { needsLarge: false, allowed: true };
  return { needsLarge: true, allowed: can(user, "system.manage") };
}

/** Backups counted by state for the summary line (the states that matter to people). */
export function summaryCounts(summary: Pick<BackupSummary, "states">): { state: BackupState; count: number }[] {
  const order: BackupState[] = ["verified", "expired", "failed", "restored", "creating", "restoring"];
  return order.map((state) => ({ state, count: summary.states[state] ?? 0 })).filter((entry) => entry.count > 0);
}
