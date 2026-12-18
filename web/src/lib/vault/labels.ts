/**
 * Sonara Vault (Phase 40): plain-words labels for the API's vocabularies (copied from the server's
 * `services/vault/registry.py`, `reports.py` and `jobs.py`) and the tones the operations pages give them. A value the
 * website doesn't know yet is shown as its key in words, never hidden.
 * Not desktop-synced; no `next/*` imports.
 */
import type { Tone } from "@/components/ui/tone-badge";

/** "rolled_back" → "Rolled back" (for values a newer server may send). */
export function humanize(value: string): string {
  const words = value.replace(/[._-]+/g, " ").trim();
  return words ? words.charAt(0).toUpperCase() + words.slice(1) : value;
}

/** The label for `key` in `labels`, or the key in words. */
export function label(labels: Readonly<Record<string, string>>, key: string | null | undefined): string {
  if (!key) return "";
  return Object.hasOwn(labels, key) ? labels[key] : humanize(key);
}

export const CATEGORY_LABELS: Record<string, string> = {
  database: "Database",
  configuration: "Configuration",
  secret_key: "Secret key",
  artwork: "Artwork",
  audio: "Audio",
  retired_audio: "Replaced originals",
  videos: "Music videos",
  originals: "Kept originals",
  extensions: "Extensions",
};

export const CATEGORY_HINTS: Record<string, string> = {
  database: "The catalog, playlists, favorites, listening history, users, settings and everything else in the database, in one consistent snapshot.",
  configuration: "Settings, profiles, storage rules and module configurations without secrets, readable without the database.",
  secret_key: "The instance secret that decrypts stored credentials. Off unless you choose it.",
  artwork: "Original cover and artist images (thumbnails are made again).",
  audio: "Audio files in the selected library folders. Read-only folders are read, never written.",
  retired_audio: "Originals Sonara Quality replaced that are still on disk.",
  videos: "Music video files and uploads.",
  originals: "The inbox quarantine, the duplicates backup folder and the compilations archive.",
  extensions: "Installed module and theme files.",
};

export const POINT_KIND_LABELS: Record<string, string> = {
  full: "Full backup",
  incremental: "Incremental backup",
  differential: "Differential backup",
  metadata: "Database and configuration",
  media: "Media only",
  configuration: "Configuration only",
  operation: "Before an operation",
  upgrade: "Before an update",
  legacy: "Earlier database backup",
};

export const POINT_STATUS_LABELS: Record<string, string> = {
  creating: "Being created",
  complete: "Complete",
  partial: "Partial",
  failed: "Failed",
  expired: "Expired",
  deleted: "Deleted",
};

export const VERIFICATION_LABELS: Record<string, string> = {
  none: "Not verified",
  uploaded: "Stored, not verified",
  integrity_verified: "Integrity verified",
  sample_restore_passed: "Sample restore passed",
  full_restore_tested: "Full restore tested",
  failed: "Verification failed",
};

export const VERIFY_LEVEL_LABELS: Record<string, string> = {
  manifest: "Manifest readable",
  existence: "Objects exist",
  size: "Sizes match",
  checksum: "Checksums match",
  decrypt: "Decrypts and matches",
  database: "Database archive valid",
  chain: "Backup chain valid",
  sample_restore: "Sample restored",
  full_restore: "Full restore tested",
};

export const VERIFICATION_RESULT_LABELS: Record<string, string> = {
  running: "Running",
  passed: "Passed",
  failed: "Failed",
  partial: "Partly passed",
  error: "Couldn’t finish",
};

export const COPY_STATE_LABELS: Record<string, string> = {
  uploading: "Being stored",
  stored: "Stored, not verified",
  verified: "Verified",
  failed: "Failed",
  missing: "Missing",
  deleted: "Deleted",
};

export const COVERAGE_STATE_LABELS: Record<string, string> = {
  complete: "Complete",
  partial: "Partial",
  excluded: "Not included",
  not_configured: "Not in this backup",
  not_applicable: "Nothing to back up",
  missing: "Not protected",
};

export const COVERAGE_REASON_LABELS: Record<string, string> = {
  missing_at_capture: "some files were missing when the backup ran",
  changed_at_capture: "some files changed while they were read",
  skipped_budget: "some files were skipped to stay within a budget",
  roots_excluded: "some library folders were left out",
  snapshot_failed: "the database snapshot failed",
  from_environment: "the secret key comes from the environment, so it isn’t backed up",
  remote_unencrypted: "an unencrypted destination off this server can’t hold the secret key unless Storage allows it",
  in_database: "extensions are kept in the database backup",
  missing: "nothing was found to back up",
};

export const JOB_KIND_LABELS: Record<string, string> = {
  backup: "Backup",
  verify: "Verification",
  restore: "Restore",
  restore_test: "Restore test",
  retention: "Retention",
  gc: "Clean-up of unused data",
  protect: "Protection before an operation",
  purge: "Permanent deletion",
  trash: "Move to the recycle bin",
  reindex: "Rebuild of the recovery index",
  sync: "Repository sync",
  rotate_key: "Key rotation",
  report: "Report",
  rollback: "Rollback",
};

export const JOB_STATUS_LABELS: Record<string, string> = {
  queued: "Queued",
  running: "Running",
  waiting: "Waiting",
  paused: "Paused",
  completed: "Completed",
  failed: "Failed",
  cancelled: "Cancelled",
};

/** Why a job waits (`waiting_for`), in plain words. */
export const WAITING_LABELS: Record<string, string> = {
  slot: "Waiting for another Vault job to finish",
  transfer: "Waiting for the transfer window",
  quota: "Waiting: a storage or transfer limit was reached",
  destination: "Waiting for the destination to be reachable",
  retry: "Waiting to try again after an error",
  approval: "Waiting for approval",
  key_not_exported: "Waiting for the new key’s recovery kit, passphrase or offline key",
  recovery_mode: "Waiting: the server is in recovery mode",
  lock: "Waiting for another change to finish",
  backup: "Waiting for a backup to finish",
  waiting: "Waiting",
};

export const ORIGIN_LABELS: Record<string, string> = {
  manual: "Started by hand",
  schedule: "Scheduled",
  flow: "Sonara Flow",
  operation: "Before an operation",
  cli: "Command line",
  system: "Sonara",
  request: "A request on the website or API",
  task: "A background task",
  migration: "A migration",
};

export const OPERATION_STATUS_LABELS: Record<string, string> = {
  protecting: "Being protected",
  protected: "Protected",
  blocked: "Blocked",
  overridden: "Went ahead without protection",
  running: "Running",
  completed: "Completed",
  failed: "Failed",
  rolled_back: "Rolled back",
};

export const REQUIREMENT_LABELS: Record<string, string> = {
  required: "Required",
  best_effort: "Best effort",
  off: "Off",
};

export const REQUIREMENT_HINTS: Record<string, string> = {
  required: "The operation waits for its protection and is blocked when it can’t be made.",
  best_effort: "Protection is made when it can; the operation goes ahead either way.",
  off: "No protection is made.",
};

/** What protection keeps for an operation kind (`protects`). */
export const PROTECTS_LABELS: Record<string, string> = {
  rows: "The affected database rows",
  media: "The affected files",
  database: "A recovery point with the database",
  revision: "A revision",
  record: "A deletion record",
  none: "Nothing yet (kept for later use)",
};

export const OPERATION_KIND_LABELS: Record<string, string> = {
  "library_root.remove": "Removing a library root",
  "tracks.purge": "Permanently deleting recordings",
  "audio_file.purge": "Permanently deleting audio files",
  "duplicates.merge": "Merging duplicates",
  "inbox.rollback": "Rolling back an inbox import",
  "inbox.delete_file": "Deleting an inbox file",
  "compilations.remove_original": "Removing a compilation original",
  "quality.replace": "Replacing audio with a better version",
  "storage.delete_source": "Deleting the source copy after a storage move",
  "library.rewrite_tags": "Writing tags into audio files",
  "library.organize": "Organizing files",
  "metadata.merge": "Merging artists or albums",
  "metadata.bulk_edit": "Bulk metadata edits",
  "playlist.replace": "Replacing a playlist’s contents",
  "migration.import": "Importing from another music app",
  "user.delete": "Deleting an account",
  "flow.replace": "Replacing a workflow",
  "settings.change": "Changing settings",
  "db.upgrade": "Updating Sonara’s database",
  "collections.cleanup": "Cleaning up a collection",
  "privacy.delete": "Deleting personal data",
  "flow.checkpoint": "A workflow’s recovery point",
};

export const ALERT_LABELS: Record<string, string> = {
  backup_failed: "Backup failed",
  backup_overdue: "Backup overdue",
  verification_failed: "Verification failed",
  verification_overdue: "Verification overdue",
  restore_test_failed: "Restore test failed",
  restore_test_overdue: "Restore test overdue",
  rpo_violated: "Recovery point objective missed",
  rto_violated: "Recovery time objective at risk",
  destination_unavailable: "Destination unavailable",
  quota_reached: "Backup limit reached",
  chain_invalid: "Backup chain broken",
  key_not_exported: "Encryption key has no recovery copy",
  unprotected_assets: "Unprotected data",
  point_expiring: "Recovery point expiring",
  protection_blocked: "Operation blocked by protection",
};

export const SEVERITY_LABELS: Record<string, string> = { info: "Information", warning: "Warning", critical: "Critical" };

export const HEALTH_LABELS: Record<string, string> = { ok: "Healthy", degraded: "Degraded", unavailable: "Unavailable", unknown: "Not checked yet" };

export const ROLE_LABELS: Record<string, string> = {
  local_rollback: "Local rollback copy",
  independent: "Independent copy",
  unknown: "Not known",
  auto: "Detect automatically",
};

export const SITE_LABELS: Record<string, string> = { onsite: "On site", offsite: "Off site", unknown: "Not known" };

export const SCHEDULE_MODE_LABELS: Record<string, string> = {
  manual: "Only when run by hand",
  interval: "Every few minutes or hours",
  hourly: "Every hour",
  daily: "Every day",
  weekly: "On chosen days",
  monthly: "Every month",
  quarterly: "Every quarter",
  yearly: "Every year",
  cron: "Cron expression",
};

export const SKIP_REASON_LABELS: Record<string, string> = {
  overlap: "the previous run was still going",
  recovery_mode: "the server was in recovery mode",
  missed: "the server wasn’t running at the time",
};

export const BACKUP_TYPE_LABELS: Record<string, string> = {
  full: "Full: everything each time",
  incremental: "Incremental: what changed since the last backup",
  differential: "Differential: what changed since the last full backup",
  metadata: "Database and configuration only",
  media: "Media only",
  configuration: "Configuration only",
};

export const COMPRESSION_LABELS: Record<string, string> = { auto: "Automatic", none: "None", gzip: "Gzip, media too" };
export const COMPRESSION_HINTS: Record<string, string> = {
  auto: "The database, configuration and file lists are compressed. Audio, video, artwork and other files are stored as they are: they rarely get smaller.",
  none: "Nothing is compressed: the database and file lists keep their usual gzip files, stored without compressing. Uses more space, less processor time.",
  gzip: "Audio, video, artwork, other files and the secret key are compressed too. Most media hardly gets smaller, so this mostly costs processor time.",
};
export const PRIORITY_LABELS: Record<string, string> = { essential: "Essential", normal: "Normal", low: "Low" };

export const PROTECTION_TARGET_LABELS: Record<string, string> = {
  none: "No target",
  "3-2-1": "3-2-1: three copies, two kinds of storage, one off site",
  "3-2-1-1-0": "3-2-1-1-0: also one copy that can’t be changed and no verification errors",
};

export const CHECK_LABELS: Record<string, string> = {
  copies: "Copies",
  failure_domains: "Separate kinds of storage",
  offsite: "A copy off site",
  immutable: "A copy that can’t be changed",
  zero_errors: "No verification errors",
};

export const CHECK_STATUS_LABELS: Record<string, string> = { met: "Met", not_met: "Not met", unknown: "Not known" };

export const OBJECTIVE_STATUS_LABELS: Record<string, string> = { met: "Met", at_risk: "At risk", missed: "Missed", unknown: "Not known", violated: "Missed", not_set: "Not set" };

export const REPORT_KIND_LABELS: Record<string, string> = {
  backup_summary: "Backup summary",
  protection: "Protection",
  restore_test: "Restore tests",
  usage: "Storage usage",
};

export const SEVERITY_TONE: Record<string, Tone> = { info: "neutral", warning: "warning", critical: "bad" };

export function pointStatusTone(status: string): Tone {
  if (status === "complete") return "good";
  if (status === "partial" || status === "creating") return "warning";
  if (status === "failed") return "bad";
  return "neutral";
}

export function verificationTone(state: string): Tone {
  if (state === "failed") return "bad";
  if (state === "none" || state === "uploaded") return "warning";
  return "good";
}

export function copyTone(state: string): Tone {
  if (state === "verified") return "good";
  if (state === "stored" || state === "uploading") return "neutral";
  if (state === "failed" || state === "missing") return "bad";
  return "neutral";
}

export function coverageTone(state: string): Tone {
  if (state === "complete") return "good";
  if (state === "partial") return "warning";
  if (state === "missing") return "bad";
  return "neutral";
}

export function jobTone(status: string): Tone {
  if (status === "completed") return "good";
  if (status === "failed") return "bad";
  if (status === "waiting" || status === "paused") return "warning";
  return "neutral";
}

export function healthTone(health: string): Tone {
  if (health === "ok") return "good";
  if (health === "degraded") return "warning";
  if (health === "unavailable") return "bad";
  return "neutral";
}

export function objectiveTone(status: string): Tone {
  if (status === "met") return "good";
  if (status === "at_risk") return "warning";
  if (status === "missed" || status === "violated") return "bad";
  return "neutral";
}

export function operationTone(status: string): Tone {
  if (status === "protected" || status === "completed") return "good";
  if (status === "blocked" || status === "failed") return "bad";
  if (status === "overridden" || status === "protecting") return "warning";
  return "neutral";
}

/** The status label of a job, with its waiting reason when it waits. */
export function jobStatusText(job: { status: string; waiting_for: string | null; cancel_requested?: boolean; pause_requested?: boolean }): string {
  if (job.status === "running" && job.cancel_requested) return "Cancelling";
  if (job.status === "running" && job.pause_requested) return "Pausing";
  if (job.status === "waiting" && job.waiting_for) return label(WAITING_LABELS, job.waiting_for);
  return label(JOB_STATUS_LABELS, job.status);
}

/**
 * Where to act on an alert, from its kind and subject (`policy`, `point`, `destination`, `vault_key`,
 * `operation_kind`). `restoreTests`: whether the Restore tests page is built (else its alerts point at the policy).
 */
export function alertLink(alert: { kind: string; subject_type: string | null; subject_id: string | null }, restoreTests = false): { href: string; label: string } | null {
  const id = alert.subject_id ? encodeURIComponent(alert.subject_id) : null;
  const policy = alert.subject_type === "policy" && id ? { href: `/vault/policies/${id}`, label: "Open the policy" } : null;
  switch (alert.kind) {
    case "backup_failed":
    case "backup_overdue":
    case "rpo_violated":
    case "rto_violated":
      return policy ?? { href: "/vault/jobs", label: "Open jobs" };
    case "verification_failed":
    case "verification_overdue":
    case "point_expiring":
      if (alert.subject_type === "point" && id) return { href: `/vault/points/${id}`, label: "Open the recovery point" };
      return policy ?? { href: "/vault/points", label: "Open recovery points" };
    case "restore_test_failed":
    case "restore_test_overdue":
      if (restoreTests) return { href: "/vault/restore-tests", label: "Open restore tests" };
      return policy;
    case "destination_unavailable":
    case "chain_invalid":
      return { href: "/vault/destinations", label: "Open destinations" };
    case "quota_reached":
      return { href: "/vault/usage", label: "Open storage usage" };
    case "key_not_exported":
      return { href: "/vault/settings#keys", label: "Open encryption keys" };
    case "unprotected_assets":
      return { href: "/vault/policies", label: "Open policies" };
    case "protection_blocked":
      return { href: alert.subject_type === "operation_kind" && id ? `/vault/operations?kind=${id}` : "/vault/operations", label: "Open protected operations" };
    default:
      return null;
  }
}
