/**
 * Sonara Migration (Phase 38), MP: portability, rollback, reports and synchronization: exports of your own data (and,
 * for administrators, server data) with expiring downloads, Sonara migration bundles, what an uploaded bundle holds,
 * this installation's id, rollback previews and rollbacks, the durable report with its CSV and diagnostic export, the
 * cutover checklist and one-way synchronization. Keys live under `migrationKeys.all` so the real-time resync refreshes
 * them. Which categories each scope and format can hold mirrors the server's `services/migrate/exports.py` and
 * `bundles.py` (the server checks again and answers 422 for anything else).
 * Not desktop-synced; no `next/*` imports.
 */
import { api, API_BASE } from "@/lib/api/client";
import type { UUID } from "@/lib/api/types";
import type { ExportFormat, ExportScope, JobView, PlanView } from "./types";
import { CATEGORY_LABELS, type MigrationCategory } from "./types";

const enc = encodeURIComponent;

// --- exports and bundles -------------------------------------------------------------------------------------------

export type ExportState = "queued" | "running" | "ready" | "failed" | "expired" | "deleted";
export type PathMode = "relative" | "mapped" | "absolute";

/** What an export may hold: the migration categories plus `relationships` (confirmed recording relationships). */
export type ExportCategory = MigrationCategory | "relationships";

export interface ExportOptions {
  /** M3U8 and XSPF: where recordings' files are said to be (`absolute` only for administrators). */
  paths?: PathMode;
  /** With `paths: "mapped"`: the folder another app finds this library in. Never shown again. */
  path_prefix?: string;
  /** Server bundles: the accounts whose personal data goes in (default: every active person). */
  users?: UUID[];
  /** Server bundles: include the audio files. */
  media?: boolean;
}

export interface ExportView {
  id: UUID;
  owner_id: UUID;
  job_id: UUID | null;
  scope: ExportScope;
  format: ExportFormat;
  categories: ExportCategory[];
  options: Omit<ExportOptions, "path_prefix">;
  state: ExportState;
  filename: string | null;
  size_bytes: number | null;
  sha256: string | null;
  counts: Record<string, number>;
  error: string | null;
  created_at: string;
  finished_at: string | null;
  expires_at: string | null;
  /** Ready and not expired. */
  downloadable: boolean;
}

export interface ExportInput {
  scope: ExportScope;
  format: ExportFormat;
  categories: ExportCategory[];
  options?: ExportOptions;
}

/** This installation, as administrators see it for moving data between servers (`GET /migration/instance`). */
export interface InstanceInfo {
  instance_id: string;
  sonara_version: string;
  bundle_format: string;
  bundle_format_version: number;
  bundle_suffix: string;
}

/** What an uploaded bundle holds (`GET /migration/uploads/{id}/bundle`), validated with every checksum. */
export interface BundleSummary {
  format_version: number;
  sonara_version: string;
  scope: ExportScope;
  exported_at: string;
  categories: string[];
  counts: Record<string, number>;
  accounts: number;
  media_files: number;
  from_this_server: boolean;
  encrypted: boolean;
}

// --- rollback, reports, cutover, sync ----------------------------------------------------------------------------

export type RollbackBlocked = "running" | "nothing_left" | "source_busy";
export type RollbackOutcome = "removed" | "restored" | "unlinked" | "kept_modified" | "kept_referenced" | "review";

export interface RollbackPreview {
  job_id: UUID;
  rollbackable: boolean;
  blocked: RollbackBlocked | null;
  blocked_reason: string | null;
  /** Journal entries still to roll back. */
  entries: number;
  classified: number;
  /** False when the journal is long: the first entries were checked one by one, the rest are counted per table. */
  complete: boolean;
  removed: number;
  restored: number;
  unlinked: number;
  kept_modified: number;
  kept_referenced: number;
  review: number;
  by_table: Record<string, Partial<Record<RollbackOutcome, number>>>;
  unclassified_by_table: Record<string, Record<string, number>>;
  events: { count: number; removable: boolean };
  aggregates: number;
  storage_jobs: number;
  examples: Partial<Record<"kept_modified" | "kept_referenced" | "review", { table: string; id: string; category: string }[]>>;
  notes: string[];
}

export interface ReportCategory {
  category: string;
  label: string;
  /** `pending`, `running`, `completed`, `completed_with_errors`, `failed` or `skipped`. */
  state: string;
  level: string | null;
  counters: Record<string, number>;
  errors: string[];
  /** How many records failed (the first ones are listed in `failures`, all of them in the CSV). */
  failures: number;
}

export interface ReportFailure {
  category: string;
  stage: string;
  key: string;
  reason: string;
  type?: string | null;
}

/** The durable report (§54.42). Import and sync reports carry everything; rollback and export reports less. */
export interface MigrationReport {
  version?: number;
  state: string;
  kind: string;
  outcome: string;
  final?: boolean;
  summary?: string[];
  source?: { platform?: string | null; name?: string | null; scope?: string | null; version?: string | null } | null;
  categories?: ReportCategory[];
  totals?: Record<string, number>;
  unsupported?: { category: string; level?: string; reason?: string | null }[];
  warnings?: string[];
  errors?: string[];
  failures?: ReportFailure[];
  removed_at_source?: Record<string, number>;
  reviews?: { open: number; by_kind: Record<string, number> };
  history?: { events: number };
  aggregates?: { statistics: number };
  rollback?: { available: boolean; reason: string | null; last?: Record<string, unknown> };
  // rollback jobs
  counters?: Record<string, number>;
  complete?: boolean;
  notes?: string[];
  // export jobs
  export?: { id: UUID; format: ExportFormat; scope: ExportScope; state: ExportState; counts: Record<string, number>; size_bytes: number | null } | null;
}

export interface ReportResponse {
  job: JobView;
  report: MigrationReport;
  journal: Record<string, Record<string, number>>;
}

export type CutoverState = "ok" | "attention" | "unknown";

export interface CutoverItem {
  key: "media" | "playlists" | "history" | "accounts" | "storage" | "reviews" | "changes";
  label: string;
  state: CutoverState;
  detail: string;
}

export interface SyncInput {
  mode: "manual" | "scheduled";
  /** Scheduled sync: 1 to 720 hours. */
  interval_hours?: number;
}

// --- the client --------------------------------------------------------------------------------------------------

export const portableKeys = {
  exports: (everyone = false) => ["migration", "exports", { everyone }] as const,
  instance: ["migration", "instance"] as const,
  bundle: (uploadId: UUID) => ["migration", "uploads", uploadId, "bundle"] as const,
  report: (jobId: UUID) => ["migration", "jobs", "detail", jobId, "report"] as const,
  rollbackPreview: (jobId: UUID) => ["migration", "jobs", "detail", jobId, "rollback-preview"] as const,
  cutover: (planId: UUID) => ["migration", "plans", "detail", planId, "cutover"] as const,
};

export const portableApi = {
  exports: (everyone = false, limit = 50) => api.get<{ items: ExportView[] }>("/migration/exports", { query: { everyone: everyone || undefined, limit } }),
  export: (id: UUID) => api.get<ExportView>(`/migration/exports/${enc(id)}`),
  /** Queue an export (`server` scope needs `migration.manage`). Bundles go through `createBundle`. */
  createExport: (input: ExportInput) => api.post<ExportView>("/migration/exports", input),
  /** Delete the file now (a running export is cancelled first). */
  deleteExport: (id: UUID) => api.delete<void>(`/migration/exports/${enc(id)}`),
  /** Queue a Sonara migration bundle: answers its job; the download appears among the exports. */
  createBundle: (input: Omit<ExportInput, "format">) => api.post<JobView>("/migration/bundles", input),
  instance: () => api.get<InstanceInfo>("/migration/instance"),
  bundleSummary: (uploadId: UUID) => api.get<BundleSummary>(`/migration/uploads/${enc(uploadId)}/bundle`),

  /** What a rollback would do. A POST because it runs the classification, but it writes nothing. */
  rollbackPreview: (jobId: UUID) => api.post<RollbackPreview>(`/migration/jobs/${enc(jobId)}/rollback-preview`),
  rollback: (jobId: UUID) => api.post<JobView>(`/migration/jobs/${enc(jobId)}/rollback`),
  report: (jobId: UUID) => api.get<ReportResponse>(`/migration/jobs/${enc(jobId)}/report`),
  diagnostics: (jobId: UUID) => api.get<Record<string, unknown>>(`/migration/jobs/${enc(jobId)}/diagnostics`),

  cutover: (planId: UUID) => api.get<{ items: CutoverItem[] }>(`/migration/plans/${enc(planId)}/cutover`),
  markCutOver: (planId: UUID) => api.post<PlanView>(`/migration/plans/${enc(planId)}/cutover`),
  /** Synchronize now (one way): a `sync` job queued for its preview. */
  syncNow: (planId: UUID) => api.post<JobView>(`/migration/plans/${enc(planId)}/sync`),
  setSync: (planId: UUID, input: SyncInput) => api.put<PlanView>(`/migration/plans/${enc(planId)}/sync`, input),
};

/** Where a ready export downloads from (a plain link: the browser sends the session cookie). */
export function exportDownloadUrl(id: UUID): string {
  return `${API_BASE}/migration/exports/${enc(id)}/download`;
}

export function reportCsvUrl(jobId: UUID): string {
  return `${API_BASE}/migration/jobs/${enc(jobId)}/report.csv`;
}

// --- what each scope and format holds ----------------------------------------------------------------------------

export const EXPORT_CATEGORY_LABELS: Record<ExportCategory, string> = { ...CATEGORY_LABELS, relationships: "Recording relationships" };

/** Categories per scope for JSON, CSV and playlist files (server `exports.SCOPE_CATEGORIES`). */
export const EXPORT_SCOPE_CATEGORIES: Record<ExportScope, readonly ExportCategory[]> = {
  personal: ["playlists", "smart_playlists", "favorites", "ratings", "follows", "history", "play_counts", "collections", "monitoring", "quality_profiles", "tags", "lyrics", "relationships", "preferences"],
  server: ["library", "tags", "lyrics", "relationships", "music_videos", "quality_profiles"],
};

/** What each file format can hold (server `exports.FORMAT_CATEGORIES`; bundles: `BUNDLE_SCOPE_CATEGORIES`). */
export const FORMAT_CATEGORIES: Record<Exclude<ExportFormat, "bundle">, readonly ExportCategory[] | "all"> = {
  m3u8: ["playlists", "smart_playlists"],
  xspf: ["playlists", "smart_playlists"],
  csv: ["playlists", "smart_playlists", "favorites", "ratings", "follows", "history", "play_counts", "tags", "library", "relationships"],
  json: "all",
};

const BUNDLE_PERSONAL: readonly ExportCategory[] = ["playlists", "smart_playlists", "favorites", "ratings", "follows", "history", "play_counts", "collections", "monitoring", "preferences", "quality_profiles", "automation"];

/** What a Sonara bundle holds per scope (server `bundles.SCOPE_CATEGORIES`). */
export const BUNDLE_SCOPE_CATEGORIES: Record<ExportScope, readonly ExportCategory[]> = {
  personal: BUNDLE_PERSONAL,
  server: [...BUNDLE_PERSONAL, "library", "tags", "lyrics", "music_videos", "settings", "media"],
};

/** The categories an export of this scope and format can hold, in the order the form lists them. */
export function exportableCategories(scope: ExportScope, format: ExportFormat): ExportCategory[] {
  if (format === "bundle") return [...BUNDLE_SCOPE_CATEGORIES[scope]];
  const allowed = FORMAT_CATEGORIES[format];
  return EXPORT_SCOPE_CATEGORIES[scope].filter((c) => allowed === "all" || allowed.includes(c));
}

export interface FormatInfo {
  value: ExportFormat;
  label: string;
  description: string;
}

export const EXPORT_FORMATS: readonly FormatInfo[] = [
  { value: "bundle", label: "Sonara migration bundle", description: "Everything another Sonara server needs to import it, with checksums. Import it there from New migration." },
  { value: "json", label: "JSON", description: "Every kind of data in one file, for scripts and other apps." },
  { value: "csv", label: "CSV", description: "Spreadsheets: one file per kind of data." },
  { value: "m3u8", label: "M3U8 playlists", description: "Playlists most players open. Recordings without a file stay listed as comments." },
  { value: "xspf", label: "XSPF playlists", description: "Playlists with ISRC and MusicBrainz identifiers, so another app can find recordings without paths." },
];

/** Whether the paths option applies (playlist files say where recordings' files are). */
export function formatHasPaths(format: ExportFormat): boolean {
  return format === "m3u8" || format === "xspf";
}

export const EXPORT_STATE_LABELS: Record<ExportState, string> = {
  queued: "Queued",
  running: "Writing",
  ready: "Ready",
  failed: "Failed",
  expired: "Expired",
  deleted: "Deleted",
};

/** Exports still being written (the list refreshes while there are any). */
export function hasActiveExports(items: readonly Pick<ExportView, "state">[]): boolean {
  return items.some((e) => e.state === "queued" || e.state === "running");
}

/** The request for an export form: bundles go to `/migration/bundles`, the rest to `/migration/exports`. */
export function exportRequest(input: ExportInput): { kind: "bundle"; body: Omit<ExportInput, "format"> } | { kind: "export"; body: ExportInput } {
  const options = cleanOptions(input);
  if (input.format === "bundle") return { kind: "bundle", body: { scope: input.scope, categories: input.categories, ...(options ? { options } : {}) } };
  return { kind: "export", body: { ...input, ...(options ? { options } : { options: undefined }) } };
}

function cleanOptions(input: ExportInput): ExportOptions | undefined {
  const raw = input.options ?? {};
  const out: ExportOptions = {};
  if (formatHasPaths(input.format) && raw.paths && raw.paths !== "relative") {
    out.paths = raw.paths;
    if (raw.paths === "mapped") out.path_prefix = (raw.path_prefix ?? "").trim();
  }
  if (input.format === "bundle" && input.scope === "server") {
    if (raw.users && raw.users.length) out.users = raw.users;
    if (input.categories.includes("media")) out.media = true;
  }
  return Object.keys(out).length ? out : undefined;
}

// --- rollback, reports, cutover helpers --------------------------------------------------------------------------

/** Imports and synchronizations can be rolled back; rollbacks and exports can't. */
export function isRollbackable(job: Pick<JobView, "kind">): boolean {
  return job.kind === "import" || job.kind === "sync";
}

/** Job states a rollback can start from (server `rollback.ROLLBACKABLE_STATES`; `rolled_back` resumes one). */
export const ROLLBACK_FROM: readonly JobView["state"][] = ["completed", "completed_with_errors", "failed", "cancelled", "rolled_back"];

/** Whether the job has stopped, so a rollback could start now (the preview says whether anything is left). */
export function canRollBackNow(job: Pick<JobView, "kind" | "state">): boolean {
  return isRollbackable(job) && ROLLBACK_FROM.includes(job.state);
}

/** One plain sentence about what a rollback would do. */
export function rollbackSummary(p: Pick<RollbackPreview, "removed" | "restored" | "kept_modified" | "kept_referenced" | "review" | "events">): string {
  const parts = [
    `${p.removed.toLocaleString()} ${p.removed === 1 ? "item" : "items"} removed`,
    `${p.restored.toLocaleString()} restored`,
    `${(p.kept_modified + p.kept_referenced).toLocaleString()} kept`,
  ];
  if (p.review) parts.push(`${p.review.toLocaleString()} for review`);
  if (p.events.count) parts.push(p.events.removable ? `${p.events.count.toLocaleString()} imported plays removed` : `${p.events.count.toLocaleString()} imported plays kept`);
  return `${parts.join(", ")}.`;
}

export const OUTCOME_LABELS: Record<string, string> = {
  completed: "Completed",
  completed_with_errors: "Completed with problems",
  failed: "Failed",
  cancelled: "Cancelled",
  rolled_back: "Rolled back",
  in_progress: "In progress",
};

export type Tone = "good" | "warning" | "bad" | "neutral";

export function outcomeTone(outcome: string): Tone {
  if (outcome === "completed" || outcome === "rolled_back") return "good";
  if (outcome === "completed_with_errors") return "warning";
  if (outcome === "failed") return "bad";
  return "neutral";
}

export function cutoverTone(state: CutoverState): Tone {
  return state === "ok" ? "good" : state === "attention" ? "warning" : "neutral";
}

export const CUTOVER_STATE_LABELS: Record<CutoverState, string> = { ok: "Done", attention: "Look first", unknown: "Not known yet" };

/** A plan's synchronization setting as the form edits it. */
export function syncSetting(plan: Pick<PlanView, "sync">): Required<SyncInput> {
  const mode = plan.sync?.mode === "scheduled" ? "scheduled" : "manual";
  const hours = Number(plan.sync?.interval_hours);
  return { mode, interval_hours: Number.isInteger(hours) && hours >= 1 && hours <= 720 ? hours : 24 };
}

/** Sources made of uploaded files have nothing new until someone uploads again: they sync by hand only (the server
 * answers 422 to a schedule for them). */
export function uploadOnly(source: { base_url: string | null; upload_ids: readonly string[] } | null): boolean {
  return !!source && !source.base_url && source.upload_ids.length > 0;
}

/** Save a JSON document as a file (reports and diagnostics). */
export function saveJson(document: unknown, filename: string): void {
  const blob = new Blob([JSON.stringify(document, null, 2)], { type: "application/json" });
  const url = URL.createObjectURL(blob);
  const link = document_link(url, filename);
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 0);
}

function document_link(url: string, filename: string): HTMLAnchorElement {
  const link = window.document.createElement("a");
  link.href = url;
  link.download = filename;
  link.rel = "noopener";
  return link;
}
