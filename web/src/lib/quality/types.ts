/**
 * Sonara Quality (Phase 36): shared types of the Quality client. Each area adds its own types in its own file
 * (`lib/quality/<area>.ts`: analysis, profiles, upgrades, lifecycle, streaming, automation, experience) so builders
 * never edit the same file; this one holds what everyone uses. Not desktop-synced; no `next/*` imports.
 */
import type { UUID } from "@/lib/api/types";

export const QUALITY_JOB_STATES = ["queued", "running", "pausing", "paused", "waiting", "ready", "completed", "failed", "cancelled"] as const;
export type QualityJobState = (typeof QUALITY_JOB_STATES)[number];
/** States in which a job still holds its key (one active upgrade or rollback per recording). */
export const QUALITY_JOB_ACTIVE: readonly QualityJobState[] = ["queued", "running", "pausing", "paused", "waiting", "ready"];

export const QUALITY_JOB_KINDS = [
  "analyze",
  "analyze_scan",
  "verify",
  "verify_scan",
  "spectrogram",
  "classify",
  "search",
  "upgrade",
  "rollback",
  "backup",
  "backup_verify",
  "backup_cleanup",
  "variant_refresh",
  "optimize_preview",
  "report",
] as const;
export type QualityJobKind = (typeof QUALITY_JOB_KINDS)[number];

export const QUALITY_JOB_STEPS = [
  "validating",
  "acquiring",
  "staged",
  "verifying",
  "analyzing",
  "matching",
  "comparing",
  "awaiting_approval",
  "backing_up",
  "registering",
  "switching",
  "confirming",
  "refreshing",
  "restoring",
  "finishing",
  "undoing",
] as const;
export type QualityJobStep = (typeof QUALITY_JOB_STEPS)[number];

export const QUALITY_WAITING_FOR = ["approval", "backup_location", "backup_capacity", "storage", "window", "budget", "acquisition"] as const;
export type QualityWaitingFor = (typeof QUALITY_WAITING_FOR)[number];

/** A durable quality job (`GET /quality/jobs/{id}`). */
export interface QualityJob {
  id: UUID;
  kind: QualityJobKind;
  state: QualityJobState;
  step: QualityJobStep | null;
  waiting_for: QualityWaitingFor | null;
  track_id: UUID | null;
  audio_file_id: UUID | null;
  candidate_id: UUID | null;
  created_by_id: UUID | null;
  progress: number | null;
  params: Record<string, unknown>;
  result: Record<string, unknown>;
  error: string | null;
  attempts: number;
  next_attempt_at: string | null;
  expires_at: string | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  updated_at: string;
}

export interface QualityJobPage {
  items: QualityJob[];
  next_cursor: string | null;
}

/** The 202 answer of a route that started (or found) a job. */
export interface QualityJobAccepted {
  job: QualityJob;
}

export interface QualityJobListParams {
  kind?: QualityJobKind;
  state?: QualityJobState;
  track_id?: UUID;
  active?: boolean;
  limit?: number;
  cursor?: string;
}

// --- shared vocabularies (the server's, services/quality and models/quality.py) --------------------------------

export const TIER_KINDS = ["preferred", "acceptable", "temporary", "emergency", "rejected"] as const;
export type TierKind = (typeof TIER_KINDS)[number];

export const COMPLIANCE = ["preferred", "acceptable", "temporary", "below_minimum", "not_assessable", "unavailable", "no_profile"] as const;
export type Compliance = (typeof COMPLIANCE)[number];

/** Where a fact came from: measured by analysis, claimed by tags or a provider, or estimated. */
export type Provenance = "measured" | "claimed" | "estimated" | "unknown";

export const INTEGRITY_STATUSES = ["unknown", "ok", "warnings", "failed", "unavailable"] as const;
export type IntegrityStatus = (typeof INTEGRITY_STATUSES)[number];

export const INTEGRITY_LEVELS = ["metadata", "container", "partial_decode", "full_decode", "checksum", "comprehensive"] as const;
export type IntegrityLevel = (typeof INTEGRITY_LEVELS)[number];

export const AUTHENTICITY_VERDICTS = ["no_indicators", "possible_lossy_origin", "likely_lossy_origin", "confirmed_by_source", "not_assessable"] as const;
export type AuthenticityVerdict = (typeof AUTHENTICITY_VERDICTS)[number];

/** `trashed`: in Sonara Vault’s recycle bin (Phase 40), out of the catalog until it’s restored. */
export const AUDIO_FILE_STATUSES = ["present", "missing", "unreadable", "retired", "trashed"] as const;
export type AudioFileStatus = (typeof AUDIO_FILE_STATUSES)[number];

/** One fact with its provenance (`FileFacts` on the server). */
export interface QualityFact<T> {
  value: T | null;
  provenance: Provenance;
  source: string | null;
  confidence: number | null;
}

/** The compact quality summary history entries, backups and comparisons carry (`FileFacts.summary()`). */
export interface QualitySummary {
  codec?: string | null;
  codec_profile?: string | null;
  bitrate_kbps?: number | null;
  sample_rate_hz?: number | null;
  bit_depth?: number | null;
  channels?: number | null;
  lossless?: boolean | null;
  duration_ms?: number | null;
  size_bytes?: number | null;
  integrity?: string | null;
  authenticity?: string | null;
}

// --- real-time (channel "quality") -----------------------------------------------------------------------------

export const QUALITY_REALTIME_EVENTS = [
  "quality.progress",
  "quality.job_updated",
  "quality.status_changed",
  "quality.candidates_changed",
  "quality.review_changed",
  "quality.backup_updated",
] as const;
export type QualityRealtimeEvent = (typeof QUALITY_REALTIME_EVENTS)[number];

/** `quality.progress` and `quality.job_updated` payloads. */
export interface QualityJobEventPayload {
  job_id: UUID;
  kind: QualityJobKind;
  state: QualityJobState;
  step: QualityJobStep | null;
  waiting_for: QualityWaitingFor | null;
  progress: number | null;
  track_id: UUID | null;
  candidate_id: UUID | null;
}
