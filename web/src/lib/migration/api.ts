/**
 * Sonara Migration (Phase 38): the shared part of the Migration center's client: query keys, and the routes every page
 * reads (source types, uploads, sources, plans, jobs and their preview and control actions) plus what Sonara Flow's
 * pickers read. Routes are under `/api/v1/migration` (session only: API keys never reach them). Builders add their
 * own clients in their own files (`lib/migration/<area>.ts`) with keys under `migrationKeys.all`, so the real-time
 * handler's resync refreshes them. Parts not built yet answer 501 `not_supported` (`isApiError(e) && e.code ===
 * "not_supported"`): show them as unavailable, never as empty.
 * Not desktop-synced; no `next/*` imports.
 */
import { api, apiRequest } from "@/lib/api/client";
import type { UUID } from "@/lib/api/types";
import type {
  ApproveInput,
  CapabilityReport,
  ConnectionResult,
  JobKind,
  JobPreview,
  JobState,
  JobView,
  Page,
  PathMapping,
  PlanInput,
  PlanView,
  ProviderInfo,
  SourceInput,
  SourcePatch,
  SourceView,
  UploadView,
} from "./types";

const enc = encodeURIComponent;

/** Query keys. Every Migration query lives under `["migration"]`; areas add theirs under the roots here. */
export const migrationKeys = {
  all: ["migration"] as const,
  overview: ["migration", "overview"] as const,
  providers: ["migration", "providers"] as const,
  uploads: ["migration", "uploads"] as const,
  sources: ["migration", "sources"] as const,
  source: (id: UUID) => ["migration", "sources", "detail", id] as const,
  capabilities: (id: UUID) => ["migration", "sources", "detail", id, "capabilities"] as const,
  plans: ["migration", "plans"] as const,
  plan: (id: UUID) => ["migration", "plans", "detail", id] as const,
  jobs: ["migration", "jobs"] as const,
  job: (id: UUID) => ["migration", "jobs", "detail", id] as const,
  preview: (id: UUID) => ["migration", "jobs", "detail", id, "preview"] as const,
  reviews: ["migration", "reviews"] as const,
  exports: ["migration", "exports"] as const,
};

export interface JobFilters {
  state?: JobState;
  kind?: JobKind;
  active?: boolean;
  source_id?: UUID;
  plan_id?: UUID;
  /** Everyone's jobs (administrators). */
  everyone?: boolean;
  limit?: number;
  cursor?: string;
}

export const migrationApi = {
  /** Every source type: available, not built yet (with the reason) or one Sonara can't read (with the reason). */
  providers: () => api.get<{ items: ProviderInfo[] }>("/migration/providers"),
  moduleAdapters: () => api.get<{ items: ProviderInfo[] }>("/migration/module-adapters"),

  uploads: (limit = 50) => api.get<{ items: UploadView[] }>("/migration/uploads", { query: { limit } }),
  upload: (id: UUID) => api.get<UploadView>(`/migration/uploads/${enc(id)}`),
  /** Upload an export file or archive (streamed; capped by the server's `migration.max_upload_mb`). */
  uploadFile: (file: Blob, filename: string, signal?: AbortSignal) => {
    const form = new FormData();
    form.append("file", file, filename);
    return apiRequest<UploadView>("/migration/uploads", { method: "POST", formData: form, signal });
  },
  deleteUpload: (id: UUID) => api.delete<void>(`/migration/uploads/${enc(id)}`),

  sources: (query: { everyone?: boolean; include_disconnected?: boolean; limit?: number } = {}) => api.get<{ items: SourceView[] }>("/migration/sources", { query: { ...query } }),
  source: (id: UUID) => api.get<SourceView>(`/migration/sources/${enc(id)}`),
  /** Connect a source: nothing is imported. The credential is sent once and never shown again (only its hint). */
  createSource: (input: SourceInput) => api.post<SourceView>("/migration/sources", input),
  /** Correct a source or replace its credential (the credential goes straight to the encrypted store). */
  updateSource: (id: UUID, changes: SourcePatch) => api.patch<SourceView>(`/migration/sources/${enc(id)}`, changes),
  /** Disconnect: the credential is deleted; the source stays with its history and mappings. */
  disconnectSource: (id: UUID) => api.delete<SourceView>(`/migration/sources/${enc(id)}`),
  testSource: (id: UUID) => api.post<ConnectionResult>(`/migration/sources/${enc(id)}/test`),
  capabilities: (id: UUID, refresh = false) => api.get<CapabilityReport>(`/migration/sources/${enc(id)}/capabilities`, { query: { refresh: refresh || undefined } }),
  pathMappings: (id: UUID) => api.get<{ items: PathMapping[] }>(`/migration/sources/${enc(id)}/path-mappings`),
  setPathMappings: (id: UUID, items: Omit<PathMapping, "id" | "position">[]) => api.put<{ items: PathMapping[] }>(`/migration/sources/${enc(id)}/path-mappings`, { items }),

  plans: (query: { state?: string; source_id?: UUID; limit?: number } = {}) => api.get<{ items: PlanView[] }>("/migration/plans", { query: { ...query } }),
  plan: (id: UUID) => api.get<PlanView>(`/migration/plans/${enc(id)}`),
  createPlan: (input: PlanInput) => api.post<PlanView>("/migration/plans", input),
  updatePlan: (id: UUID, changes: Partial<Omit<PlanInput, "source_id">> & { state?: "draft" | "ready" }) => api.patch<PlanView>(`/migration/plans/${enc(id)}`, changes),
  /** Archive a plan (kept for its jobs' history; refused while one of its jobs is active). */
  archivePlan: (id: UUID) => api.delete<void>(`/migration/plans/${enc(id)}`),

  jobs: (filters: JobFilters = {}) => api.get<Page<JobView>>("/migration/jobs", { query: { ...filters } }),
  job: (id: UUID) => api.get<JobView>(`/migration/jobs/${enc(id)}`),
  /** A job from a plan, queued for its preview (409 `job_active` with `details.job_id` when one is in progress). */
  createJob: (planId: UUID, kind: "import" | "sync" = "import") => api.post<JobView>("/migration/jobs", { plan_id: planId, kind }),
  /** 409 `no_preview` until the preview is made. */
  preview: (id: UUID) => api.get<JobPreview>(`/migration/jobs/${enc(id)}/preview`),
  previewAgain: (id: UUID) => api.post<JobView>(`/migration/jobs/${enc(id)}/preview`),
  /** Approve what the person saw: 409 `preview_stale` (`details.reason`) when the preview changed or expired. */
  approve: (id: UUID, input: ApproveInput) => api.post<JobView>(`/migration/jobs/${enc(id)}/approve`, input),
  start: (id: UUID) => api.post<JobView>(`/migration/jobs/${enc(id)}/start`),
  pause: (id: UUID) => api.post<JobView>(`/migration/jobs/${enc(id)}/pause`),
  resume: (id: UUID) => api.post<JobView>(`/migration/jobs/${enc(id)}/resume`),
  cancel: (id: UUID) => api.post<JobView>(`/migration/jobs/${enc(id)}/cancel`),
  retry: (id: UUID) => api.post<JobView>(`/migration/jobs/${enc(id)}/retry`),
};

/** What Sonara Flow's `migration_source` and `migration_job` pickers read (your own; administrators everyone's). */
export const migrationPickerApi = {
  sources: () => api.get<{ items: SourceView[] }>("/migration/sources", { query: { include_disconnected: false, limit: 200 } }),
  jobs: () => api.get<Page<JobView>>("/migration/jobs", { query: { limit: 100 } }),
};

export const migrationPickerKeys = {
  sources: ["migration", "sources", "picker"] as const,
  jobs: ["migration", "jobs", "picker"] as const,
};
