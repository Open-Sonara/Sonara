/**
 * Sonara Migration (Phase 38), MX: the Migration center's own client and shapes: the dashboard and a job's measured
 * metrics (`services/migrate/overview.py`), the wizard's server-side draft (`wizard.py`), the review queue
 * (`reviews.py`), user mapping with conflicts, suggestions, account states and claim links (`accounts.py`), the data
 * categories and the `migration` settings group. Query keys live under `migrationKeys`, so the real-time handler's
 * refreshes reach them (a job's metrics under `migrationKeys.job(id)`). Plain helpers for the pages are here too, so
 * they can be tested without rendering.
 * Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import { isApiError } from "@/lib/api/errors";
import type { UUID } from "@/lib/api/types";
import { migrationKeys } from "./api";
import type {
  JobKind,
  JobState,
  JobWaitingFor,
  MediaMode,
  MigrationCategory,
  Page,
  PlanView,
  ReviewAction,
  ReviewItemView,
  ReviewKind,
  ReviewState,
  SourceScope,
  StageName,
  StageState,
  UserMapping,
  UserMappingAction,
  WizardStep,
} from "./types";

const enc = encodeURIComponent;

// --- shapes -----------------------------------------------------------------------------------------------------

/** `GET /migration/categories`: every data category, whether people may import it themselves and whether it's built. */
export interface CategoryInfo {
  key: MigrationCategory;
  label: string;
  description: string;
  /** A person with `migration.use` may import it into their own account. */
  personal: boolean;
  /** Needs `migration.manage`. */
  manage_only: boolean;
  /** Importing it is built on this server (never offered as working when false). */
  built: boolean;
}

export type CategoryRunState = StageState | "pending";
export type EtaReason = "measuring" | "unknown_total" | "transfer_not_measured" | "not_running";

export interface CategoryMetrics {
  category: MigrationCategory;
  label: string;
  state: CategoryRunState;
  discovered: number;
  imported: number;
  matched: number;
  merged: number;
  skipped: number;
  failed: number;
  review: number;
  duplicates_prevented: number;
  bytes: number;
  expected: number | null;
  /** Why the category can't run here (the source doesn't offer it, or its source type isn't available on this server). */
  unavailable: string | null;
  error: string | null;
  stages: { stage: StageName; state: StageState }[];
}

export interface QuotaNote {
  kind: string;
  /** What the job is waiting for right now (false: an allowance the preview listed). */
  active: boolean;
  category?: MigrationCategory;
  text: string;
}

/** `GET /migration/jobs/{id}/metrics` (§54.41). `eta_seconds` only once enough measurements exist (`eta_reason` otherwise). */
export interface JobMetrics {
  job_id: UUID;
  kind: JobKind;
  state: JobState;
  step: string | null;
  waiting_for: JobWaitingFor | null;
  plan: { id: UUID; name: string; mode: "simple" | "advanced" } | null;
  source: { id: UUID; name: string; adapter: string; adapter_name: string | null; scope: SourceScope } | null;
  media_mode: MediaMode | null;
  current: { category: MigrationCategory; label: string; stage: StageName | null } | null;
  progress: { fraction: number | null; processed: number; expected: number | null; categories_done: number; categories_total: number };
  processed: number;
  imported: number;
  matched: number;
  merged: number;
  skipped: number;
  duplicates_prevented: number;
  failed: number;
  review: number;
  bytes: number;
  speed: { records_per_s: number; bytes_per_s: number | null; samples: number; span_s: number } | null;
  remaining: { records: number | null; bytes: number | null; categories: number };
  eta_seconds: number | null;
  eta_at: string | null;
  eta_reason: EtaReason | null;
  quotas: QuotaNote[];
  categories: CategoryMetrics[];
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  preview_expires_at: string | null;
  error: string | null;
}

export interface JobSummary {
  job_id: UUID;
  kind: JobKind;
  state: JobState;
  waiting_for: JobWaitingFor | null;
  plan_name: string | null;
  source: { id: UUID; name: string; adapter: string; adapter_name: string | null } | null;
  imported: number;
  matched: number;
  failed: number;
  review: number;
  created_at: string;
  finished_at: string | null;
  preview_expires_at: string | null;
}

export interface ReviewCounts {
  open: number;
  deferred: number;
  kinds: Partial<Record<ReviewKind, number>>;
}

/** `GET /migration/overview`: one's own migrations (administrators: everyone's with `everyone`). */
export interface MigrationOverview {
  everyone: boolean;
  counts: { active: number; awaiting_approval: number; paused: number; waiting: number; completed: number; completed_with_errors: number; failed: number; cancelled: number; rolled_back: number };
  active: JobMetrics[];
  awaiting_approval: JobSummary[];
  recent: JobSummary[];
  reviews: ReviewCounts;
  sources: { active: number; error: number; disconnected: number };
  plans: { draft: number; ready: number };
}

export interface WizardStepState {
  key: WizardStep;
  label: string;
  applies: boolean;
  /** Why the step doesn't apply to this draft. */
  reason: string | null;
  done: boolean;
}

/** `GET /migration/plans/{id}/wizard`: the server-side draft (resumes at `next` in any session). */
export interface WizardState {
  plan_id: UUID;
  mode: "simple" | "advanced";
  steps: WizardStepState[];
  current: WizardStep | null;
  next: WizardStep | null;
  complete: boolean;
  job_id: UUID | null;
}

export interface ReviewFilters {
  state?: ReviewState | "all";
  kind?: ReviewKind;
  job_id?: UUID;
  source_id?: UUID;
  everyone?: boolean;
  limit?: number;
  cursor?: string;
}

export interface BulkResult {
  resolved: number;
  skipped: { id: UUID; reason: string }[];
}

export type ConflictKind = "missing_account" | "inactive_account" | "same_account" | "mapped_elsewhere" | "excluded_with_data";

export interface UserMappingConflict {
  kind: ConflictKind;
  /** `blocking` stops the migration; `warning` is shown with the preview. */
  severity: "blocking" | "warning";
  text: string;
  source_user_ids: string[];
  user_id: UUID | null;
}

/** `GET /migration/plans/{id}/user-mappings`: `conflicts` is null while those checks aren't built (never an empty list). */
export interface UserMappingsAnswer {
  items: UserMapping[];
  conflicts: UserMappingConflict[] | null;
}

export interface AccountState {
  source_user_id: string;
  action: UserMappingAction;
  user_id: UUID | null;
  username: string | null;
  display_name: string | null;
  active: boolean;
  claimed: boolean;
  invite: { id: UUID; status: "pending" | "used" | "expired" | "revoked"; expires_at: string } | null;
}

export interface UserSuggestion {
  source_user_id: string;
  name: string | null;
  display_name: string | null;
  is_admin: boolean;
  /** What these credentials can read of the account, per category. */
  readable: Record<string, string>;
  mapping: { action: UserMappingAction; user_id: UUID | null } | null;
  suggestions: { user_id: UUID; username: string; display_name: string; active: boolean; reason: string }[];
}

/** The answer to issuing a claim link: the token is in it only (shown once). */
export interface ClaimLink {
  invite_id: UUID;
  user_id: UUID;
  username: string;
  token: string;
  path: string;
  expires_at: string;
}

/** The `migration` settings group (administrators; `PUT` replaces the whole group). */
export interface MigrationSettings {
  allow_private_networks: boolean;
  allow_loopback: boolean;
  max_upload_mb: number;
  upload_retention_hours: number;
  max_concurrent_jobs: number;
  default_automation_policy: "suppress" | "defer";
  history_dedupe_seconds: number;
  batch_size: number;
  keep_credentials_default: boolean;
  temp_retention_hours: number;
  [key: string]: unknown;
}

// --- keys and client --------------------------------------------------------------------------------------------

export const centerKeys = {
  overview: (everyone: boolean) => [...migrationKeys.overview, { everyone }] as const,
  categories: ["migration", "categories"] as const,
  metrics: (jobId: UUID) => [...migrationKeys.job(jobId), "metrics"] as const,
  wizard: (planId: UUID) => [...migrationKeys.plan(planId), "wizard"] as const,
  userMappings: (planId: UUID) => [...migrationKeys.plan(planId), "user-mappings"] as const,
  accounts: (planId: UUID) => [...migrationKeys.plan(planId), "accounts"] as const,
  suggestions: (planId: UUID) => [...migrationKeys.plan(planId), "user-suggestions"] as const,
  reviews: (filters: ReviewFilters) => [...migrationKeys.reviews, "list", filters] as const,
  reviewCounts: (everyone: boolean) => [...migrationKeys.reviews, "counts", { everyone }] as const,
  history: (filters: Record<string, unknown>) => [...migrationKeys.jobs, "history", filters] as const,
  settings: ["migration", "settings"] as const,
};

export const centerApi = {
  overview: (everyone = false) => api.get<MigrationOverview>("/migration/overview", { query: { everyone: everyone || undefined } }),
  categories: () => api.get<{ items: CategoryInfo[] }>("/migration/categories"),
  metrics: (jobId: UUID) => api.get<JobMetrics>(`/migration/jobs/${enc(jobId)}/metrics`),

  wizard: (planId: UUID) => api.get<WizardState>(`/migration/plans/${enc(planId)}/wizard`),
  /** Complete one step (validated on the server; 422 with the problems per field). */
  advance: (planId: UUID, step: WizardStep, data: Record<string, unknown> = {}) => api.post<PlanView>(`/migration/plans/${enc(planId)}/wizard`, { step, data }),

  reviews: (filters: ReviewFilters = {}) => api.get<Page<ReviewItemView>>("/migration/reviews", { query: { ...filters } }),
  reviewCounts: (everyone = false) => api.get<ReviewCounts>("/migration/reviews/counts", { query: { everyone: everyone || undefined } }),
  resolve: (id: UUID, action: ReviewAction, data: Record<string, unknown> = {}) => api.post<ReviewItemView>(`/migration/reviews/${enc(id)}/resolve`, { action, data }),
  bulkResolve: (ids: UUID[], action: ReviewAction, data: Record<string, unknown> = {}) => api.post<BulkResult>("/migration/reviews/resolve", { ids, action, data }),

  userMappings: (planId: UUID) => api.get<UserMappingsAnswer>(`/migration/plans/${enc(planId)}/user-mappings`),
  setUserMapping: (planId: UUID, input: { source_user_id: string; action: UserMappingAction; user_id?: UUID | null; source_user_name?: string | null }) =>
    api.put<PlanView>(`/migration/plans/${enc(planId)}/user-mappings`, input),
  deleteUserMapping: (planId: UUID, sourceUserId: string) => api.delete<void>(`/migration/plans/${enc(planId)}/user-mappings/${enc(sourceUserId)}`),
  accounts: (planId: UUID) => api.get<{ items: AccountState[]; conflicts: UserMappingConflict[] }>(`/migration/plans/${enc(planId)}/accounts`),
  /** The source's accounts, read from the source, with suggested Sonara accounts (`{ items: [] }` for a source without accounts). Never applied automatically. */
  suggestions: (planId: UUID) => api.get<{ items: UserSuggestion[] }>(`/migration/plans/${enc(planId)}/user-suggestions`),
  claimLink: (planId: UUID, sourceUserId: string, input: { email?: string | null; expires_in_hours?: number } = {}) =>
    api.post<ClaimLink>(`/migration/plans/${enc(planId)}/user-mappings/${enc(sourceUserId)}/claim-link`, input),

  settings: () => api.get<MigrationSettings>("/settings/migration"),
  /** `PUT /settings/migration` replaces the group: read, merge and write the whole object. */
  saveSettings: async (changes: Partial<MigrationSettings>) => {
    const current = await api.get<MigrationSettings>("/settings/migration");
    return api.put<MigrationSettings>("/settings/migration", { ...current, ...changes });
  },
};

// --- helpers ----------------------------------------------------------------------------------------------------

/** Whether an error is the server's 501 `not_supported` (a source Sonara can't read, or a module's source type that was turned off): show it as unavailable. */
export function isNotSupported(error: unknown): boolean {
  return isApiError(error) && error.code === "not_supported";
}

/** "About 3 minutes left" once measured; otherwise why there is no estimate (never a made-up one). */
export function etaText(metrics: Pick<JobMetrics, "eta_seconds" | "eta_reason">): string | null {
  if (metrics.eta_seconds !== null) return `About ${durationWords(metrics.eta_seconds)} left`;
  switch (metrics.eta_reason) {
    case "measuring":
      return "Measuring the speed before estimating the time left";
    case "unknown_total":
      return "The source didn’t say how much there is, so there’s no estimate";
    case "transfer_not_measured":
      return "Files still have to be transferred; the time left appears once the transfer speed is measured";
    default:
      return null;
  }
}

/** 45 → "less than a minute", 125 → "2 minutes", 5400 → "1 hour 30 minutes". */
export function durationWords(seconds: number): string {
  if (seconds < 60) return "less than a minute";
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `${minutes} minute${minutes === 1 ? "" : "s"}`;
  const hours = Math.floor(minutes / 60);
  const rest = minutes % 60;
  const h = `${hours} hour${hours === 1 ? "" : "s"}`;
  return rest ? `${h} ${rest} minute${rest === 1 ? "" : "s"}` : h;
}

export function speedText(speed: JobMetrics["speed"]): string | null {
  if (!speed) return null;
  const records = speed.records_per_s >= 10 ? Math.round(speed.records_per_s).toLocaleString("en-US") : speed.records_per_s.toFixed(1);
  return `${records} records a second`;
}

export type Tone = "good" | "warning" | "bad" | "neutral";

export function jobTone(state: JobState): Tone {
  switch (state) {
    case "completed":
      return "good";
    case "completed_with_errors":
    case "paused":
    case "waiting":
    case "ready":
      return "warning";
    case "failed":
      return "bad";
    default:
      return "neutral";
  }
}

export const WAITING_LABELS: Record<JobWaitingFor, string> = {
  approval: "Waiting for your approval",
  storage: "Waiting for Sonara Storage",
  window: "Waiting for the transfer window",
  budget: "Waiting: the spending budget is reached",
  quota: "Waiting: a storage allowance is used up",
  source: "Waiting for the source to answer",
  review: "Waiting for review decisions",
  resources: "Waiting for other migrations to finish",
};

export const REVIEW_KIND_LABELS: Record<ReviewKind, string> = {
  unmatched_recording: "Recording not found",
  ambiguous_artist: "Which artist?",
  conflicting_edition: "Conflicting edition",
  incorrect_version: "Possibly the wrong version",
  metadata_conflict: "Metadata conflict",
  duplicate_candidate: "Possible duplicate",
  unsupported_smart_rule: "Smart playlist rule not supported",
  user_mapping_conflict: "Account not mapped",
  unresolved_path: "File path not found",
  unavailable_file: "Source file unavailable",
  ambiguous_listen: "Unclear listening event",
  unsupported_quality_rule: "Quality rule not supported",
  unsupported_monitoring_rule: "Monitoring rule not supported",
  over_limit: "Over a limit",
  playlist_conflict: "Playlist already exists",
  rollback_conflict: "Changed since the migration",
};

export const REVIEW_ACTION_LABELS: Record<ReviewAction, string> = {
  confirm: "Confirm",
  reject: "Reject",
  choose: "Choose a recording",
  search: "Search",
  keep_separate: "Keep separate",
  skip: "Skip",
  defer: "Decide later",
  create_wishlist: "Add to wishlist",
  correct_mapping: "Correct",
  retry: "Retry",
  dismiss: "Dismiss",
};

/** Actions that need a choice per item: never offered for several items at once. */
export const PER_ITEM_ACTIONS: readonly ReviewAction[] = ["choose", "search", "correct_mapping"];

/** The actions every selected item offers (bulk resolution), in the queue's order. */
export function commonActions(items: Pick<ReviewItemView, "actions">[]): ReviewAction[] {
  if (items.length === 0) return [];
  const order = Object.keys(REVIEW_ACTION_LABELS) as ReviewAction[];
  return order.filter((action) => !PER_ITEM_ACTIONS.includes(action) && items.every((item) => action === "defer" || item.actions.includes(action)));
}

function text(value: unknown): string | null {
  return typeof value === "string" && value.trim() ? value.trim() : null;
}

/** A review item's title and the line under it, from what the writer put in its payload. */
export function describeReview(item: Pick<ReviewItemView, "kind" | "payload" | "source_key">): { title: string; detail: string | null } {
  const p = item.payload ?? {};
  const artists = Array.isArray(p.artists) ? p.artists.filter((a): a is string => typeof a === "string") : text(p.artist) ? [text(p.artist) as string] : [];
  const title = text(p.title) ?? text(p.display_name) ?? text(p.name) ?? text(p.path) ?? item.source_key;
  const parts = [artists.join(", ") || null, text(p.album), text(p.reason)].filter(Boolean);
  return { title, detail: parts.length ? parts.join(" · ") : null };
}

export interface Candidate {
  dest_type: string;
  dest_id: UUID;
  title: string | null;
  artists: string[];
  album: string | null;
  duration_ms: number | null;
}

/** The recordings a search (or the writer) offered for an item. */
export function candidates(item: Pick<ReviewItemView, "payload">): Candidate[] {
  const raw = item.payload?.candidates;
  if (!Array.isArray(raw)) return [];
  return raw.flatMap((c) => {
    if (!c || typeof c !== "object") return [];
    const v = c as Record<string, unknown>;
    const id = text(v.dest_id) ?? text(v.track_id);
    if (!id) return [];
    return [{ dest_type: text(v.dest_type) ?? "track", dest_id: id, title: text(v.title), artists: Array.isArray(v.artists) ? v.artists.filter((a): a is string => typeof a === "string") : [], album: text(v.album), duration_ms: typeof v.duration_ms === "number" ? v.duration_ms : null }];
  });
}

export const USER_ACTION_LABELS: Record<UserMappingAction, string> = {
  existing: "An existing Sonara account",
  create: "A new account, claimed by invitation",
  historical: "A profile that holds the data (claimable later)",
  exclude: "Don’t import",
};

/** The wizard's page path for a draft. */
export function wizardHref(planId: UUID): string {
  return `/migration/new?plan=${enc(planId)}`;
}

/** A count with its noun: 1 record, 2 records. */
export function plural(count: number, noun: string, many = `${noun}s`): string {
  return `${count.toLocaleString("en-US")} ${count === 1 ? noun : many}`;
}
