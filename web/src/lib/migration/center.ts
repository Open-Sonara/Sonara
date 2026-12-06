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

/** What each action does for each kind of item, in the person's words (the server's `KIND_ACTIONS`). */
const KIND_ACTION_LABELS: Partial<Record<ReviewKind, Partial<Record<ReviewAction, string>>>> = {
  unmatched_recording: { confirm: "Use the suggestion", reject: "Not this one" },
  incorrect_version: { confirm: "Use the suggestion", reject: "Not this one" },
  duplicate_candidate: { keep_separate: "Keep both" },
  ambiguous_artist: { choose: "Choose the artist", keep_separate: "Keep as a separate artist" },
  conflicting_edition: { confirm: "Keep the suggested album", choose: "Choose the album" },
  metadata_conflict: { confirm: "Use the source’s values", skip: "Keep Sonara’s values", choose: "Choose per field" },
  unsupported_smart_rule: { confirm: "Keep without these rules", keep_separate: "Keep as a snapshot", choose: "Write new rules", skip: "Don’t import it" },
  user_mapping_conflict: { correct_mapping: "Map the account", skip: "Don’t import it" },
  unresolved_path: { retry: "Retry on the next run" },
  unavailable_file: { retry: "Retry on the next run" },
  ambiguous_listen: { keep_separate: "Keep both plays", choose: "Same play: merge" },
  unsupported_quality_rule: { confirm: "Acknowledge" },
  unsupported_monitoring_rule: { retry: "Retry on the next run" },
  over_limit: { retry: "Retry once there’s room" },
  playlist_conflict: { keep_separate: "Create it beside yours", choose: "Add to one of your playlists", skip: "Leave it out" },
  rollback_conflict: { skip: "Keep it as it is" },
};

/** An action's label for one kind of item. */
export function actionLabel(kind: ReviewKind, action: ReviewAction): string {
  return KIND_ACTION_LABELS[kind]?.[action] ?? REVIEW_ACTION_LABELS[action] ?? action;
}

/** Actions that need a choice per item: never offered for several items at once. */
export const PER_ITEM_ACTIONS: readonly ReviewAction[] = ["choose", "search", "correct_mapping"];

/** Bulk actions that change something worth seeing per item (the server's `BULK_ONE_AT_A_TIME`): the source's values
 * over Sonara's, a smart playlist without some of its rules. */
export const ONE_AT_A_TIME: readonly (readonly [ReviewKind, ReviewAction])[] = [
  ["metadata_conflict", "confirm"],
  ["unsupported_smart_rule", "confirm"],
];

function oneAtATime(kind: ReviewKind, action: ReviewAction): boolean {
  return ONE_AT_A_TIME.some(([k, a]) => k === kind && a === action);
}

/** The actions every selected item offers (bulk resolution), in the queue's order: never one that needs a choice per
 * item, or one that's decided one at a time for some selected kind. */
export function commonActions(items: Pick<ReviewItemView, "actions" | "kind">[]): ReviewAction[] {
  if (items.length === 0) return [];
  const order = Object.keys(REVIEW_ACTION_LABELS) as ReviewAction[];
  return order.filter(
    (action) => !PER_ITEM_ACTIONS.includes(action) && items.every((item) => (action === "defer" || item.actions.includes(action)) && !oneAtATime(item.kind, action)),
  );
}

/** A bulk action's label: the kind's own words when every selected item is of one kind. */
export function bulkLabel(items: Pick<ReviewItemView, "kind">[], action: ReviewAction): string {
  const kinds = new Set(items.map((i) => i.kind));
  return kinds.size === 1 ? actionLabel(items[0].kind, action) : REVIEW_ACTION_LABELS[action];
}

function text(value: unknown): string | null {
  return typeof value === "string" && value.trim() ? value.trim() : null;
}

function strings(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((v): v is string => typeof v === "string" && v.trim() !== "") : [];
}

const PATH_REASONS: Record<string, string> = {
  unmapped_folder: "No path mapping covers its folder.",
  outside_library: "Its mapped path would be outside the library.",
  ambiguous: "More than one library file answers its path.",
  different_file: "The file at its mapped path is a different file.",
  missing: "The file isn’t at its mapped path.",
};

const ROLLBACK_TABLES: Record<string, string> = {
  playlists: "A playlist",
  playlist_entries: "A playlist entry",
  smart_playlists: "A smart playlist",
  favorites: "A favorite",
  followed_artists: "A followed artist",
  tracks: "A recording’s metadata",
  collections: "A collection",
  users: "An account",
};

/** A review item's title and the line under it, from what the writer put in its payload (per kind). */
export function describeReview(item: Pick<ReviewItemView, "kind" | "payload" | "source_key">): { title: string; detail: string | null } {
  const p = item.payload ?? {};
  const artists = strings(p.artists).length ? strings(p.artists) : text(p.artist) ? [text(p.artist) as string] : [];
  const fallback = text(p.title) ?? text(p.display_name) ?? text(p.name) ?? text(p.album) ?? text(p.file) ?? text(p.path) ?? item.source_key;
  const join = (...parts: (string | null | undefined)[]) => {
    const kept = parts.filter((v): v is string => Boolean(v));
    return kept.length ? kept.join(" · ") : null;
  };
  const many = (count: number, noun: string) => (count > 1 ? `${count} ${noun}` : null);
  switch (item.kind) {
    case "ambiguous_artist":
      return { title: text(p.name) ?? fallback, detail: join(many(candidates(item).length, "artists have this name"), item.payload?.entity_type === "follow" ? "Among the artists you follow" : null) };
    case "conflicting_edition":
      return { title: text(p.album) ?? fallback, detail: many(candidates(item).length, "editions in your library") };
    case "metadata_conflict": {
      const fields = metadataFields(item).map((f) => f.label);
      return { title: text(p.title) ?? fallback, detail: fields.length ? `Differs: ${fields.join(", ")}` : null };
    }
    case "unsupported_smart_rule": {
      const untranslated = strings(p.untranslated);
      return { title: text(p.name) ?? fallback, detail: join(untranslated.length ? `Not expressible in Sonara: ${untranslated.join("; ")}` : text(p.text)) };
    }
    case "playlist_conflict":
      return {
        title: text(p.name) ?? fallback,
        detail: join(text(p.existing_name) ? `You already have “${text(p.existing_name)}”` : null, typeof p.entries === "number" ? plural(p.entries, "entry", "entries") + " in the source" : null),
      };
    case "ambiguous_listen":
      return { title: text(p.title) ?? fallback, detail: join(artists.join(", ") || null, many(listenPlays(item).length, "plays it could be") ?? "It could be a play you already have") };
    case "unresolved_path":
    case "unavailable_file":
      return { title: text(p.file) ?? text(p.path) ?? fallback, detail: join(text(p.library), PATH_REASONS[String(p.reason)] ?? text(p.reason)) };
    case "unsupported_quality_rule":
      return { title: join(text(p.profile), text(p.rule)) ?? fallback, detail: text(p.reason) };
    case "unsupported_monitoring_rule":
    case "over_limit":
      return { title: text(p.name) ?? fallback, detail: text(p.message) ?? text(p.text) };
    case "rollback_conflict":
      return { title: `${ROLLBACK_TABLES[String(p.table)] ?? "A row"} changed since the migration`, detail: "Rolling back left it as it is, because it changed after the migration made it." };
    case "user_mapping_conflict":
      return { title: text(p.display_name) ?? text(p.name) ?? fallback, detail: text(p.reason) };
    default:
      return { title: fallback, detail: join(artists.join(", ") || null, text(p.album), text(p.reason)) };
  }
}

export interface Candidate {
  dest_type: string;
  dest_id: UUID;
  title: string | null;
  artists: string[];
  album: string | null;
  duration_ms: number | null;
  /** What tells same-named candidates apart (recordings credited, MusicBrainz id…). */
  detail: string | null;
}

/** The recordings, albums or artists a search (or the writer) offered for an item. */
export function candidates(item: Pick<ReviewItemView, "payload">): Candidate[] {
  const raw = item.payload?.candidates;
  if (!Array.isArray(raw)) return [];
  return raw.flatMap((c) => {
    if (!c || typeof c !== "object") return [];
    const v = c as Record<string, unknown>;
    const id = text(v.dest_id) ?? text(v.track_id);
    if (!id) return [];
    return [{ dest_type: text(v.dest_type) ?? "track", dest_id: id, title: text(v.title), artists: strings(v.artists), album: text(v.album), duration_ms: typeof v.duration_ms === "number" ? v.duration_ms : null, detail: text(v.detail) }];
  });
}

/** What a candidate choice sends: a recording by `track_id`, anything else by `dest_type`/`dest_id`. */
export function candidateData(candidate: Pick<Candidate, "dest_type" | "dest_id">): Record<string, unknown> {
  return candidate.dest_type === "track" ? { track_id: candidate.dest_id } : { dest_type: candidate.dest_type, dest_id: candidate.dest_id };
}

const FIELD_LABELS: Record<string, string> = {
  title: "Title",
  artists: "Artists",
  album: "Album",
  track_number: "Track number",
  disc_number: "Disc number",
  year: "Year",
  isrc: "ISRC",
  explicit: "Explicit",
  composer: "Composer",
};

function shown(value: unknown): string {
  if (value === null || value === undefined || value === "") return "(empty)";
  if (typeof value === "boolean") return value ? "Yes" : "No";
  if (Array.isArray(value)) return value.map(shown).join(", ");
  if (typeof value === "object") {
    const v = value as Record<string, unknown>;
    return [text(v.title), text(v.album_artist)].filter(Boolean).join(" — ") || "(empty)";
  }
  return String(value);
}

export interface MetadataField {
  field: string;
  label: string;
  source: string;
  current: string;
}

/** A metadata conflict's fields: the source's value and Sonara's, as shown to the person. */
export function metadataFields(item: Pick<ReviewItemView, "payload">): MetadataField[] {
  const raw = item.payload?.fields;
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return [];
  return Object.entries(raw as Record<string, unknown>).flatMap(([field, value]) => {
    if (!value || typeof value !== "object") return [];
    const v = value as Record<string, unknown>;
    return [{ field, label: FIELD_LABELS[field] ?? field, source: shown(v.source), current: shown(v.current) }];
  });
}

export interface ListenPlay {
  event_id: UUID;
  started_at: string | null;
  played_ms: number | null;
  duration_ms: number | null;
  /** Where it came from: Sonara itself, or an imported source's name. */
  source: string | null;
  native: boolean;
}

/** The plays an ambiguous imported play could be (the candidates the history writer listed). */
export function listenPlays(item: Pick<ReviewItemView, "payload">): ListenPlay[] {
  const raw = item.payload?.candidates;
  if (!Array.isArray(raw)) return [];
  return raw.flatMap((c) => {
    if (!c || typeof c !== "object") return [];
    const v = c as Record<string, unknown>;
    const id = text(v.event_id);
    if (!id) return [];
    const num = (x: unknown) => (typeof x === "number" ? x : null);
    return [{ event_id: id, started_at: text(v.started_at), played_ms: num(v.played_ms), duration_ms: num(v.duration_ms), source: text(v.source), native: v.native === true }];
  });
}

/** The panel a kind's per-item choice opens (none: its actions are buttons). */
export type ReviewPanel = "recording" | "album" | "artist" | "metadata" | "smart" | "playlist" | "listen" | "account";

export function reviewPanel(item: Pick<ReviewItemView, "kind" | "actions" | "payload">): ReviewPanel | null {
  const has = (a: ReviewAction) => item.actions.includes(a);
  switch (item.kind) {
    case "unmatched_recording":
    case "incorrect_version":
      return has("choose") || has("search") || (has("correct_mapping") && candidates(item).length > 0) ? "recording" : null;
    case "conflicting_edition":
      return has("choose") && candidates(item).length > 0 ? "album" : null;
    case "ambiguous_artist":
      return has("choose") && candidates(item).length > 0 ? "artist" : null;
    case "metadata_conflict":
      return has("choose") && metadataFields(item).length > 0 ? "metadata" : null;
    case "unsupported_smart_rule":
      return has("choose") ? "smart" : null;
    case "playlist_conflict":
      return has("choose") && item.payload?.smart !== true ? "playlist" : null;
    case "ambiguous_listen":
      return has("choose") && listenPlays(item).length > 0 ? "listen" : null;
    case "user_mapping_conflict":
      return has("correct_mapping") ? "account" : null;
    default:
      return null;
  }
}

export const PANEL_LABELS: Record<ReviewPanel, string> = {
  recording: "Find the recording",
  album: "Choose the album",
  artist: "Choose the artist",
  metadata: "Choose per field",
  smart: "Write new rules",
  playlist: "Add to one of your playlists",
  listen: "Compare the plays",
  account: "Map the account",
};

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
