/**
 * Sonara Quality (Phase 36): the shared part of the Quality client (jobs) and the query-key roots. Each area adds its
 * own client in its own file (`lib/quality/<area>.ts`) with keys under `qualityKeys.all`, so the real-time handler's
 * resync refreshes them. Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import type { UUID } from "@/lib/api/types";
import type { QualityJob, QualityJobAccepted, QualityJobListParams, QualityJobPage } from "./types";

const enc = encodeURIComponent;

/** A query string from defined, non-empty values (arrays repeat the key: `?track_id=a&track_id=b`). */
export function qualityQuery(params: object): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params) as [string, unknown][]) {
    if (value === undefined || value === null || value === "") continue;
    if (Array.isArray(value)) for (const item of value) search.append(key, String(item));
    else search.set(key, String(value));
  }
  const text = search.toString();
  return text ? `?${text}` : "";
}

export const qualityJobsApi = {
  list: (params: QualityJobListParams = {}) => api.get<QualityJobPage>(`/quality/jobs${qualityQuery(params)}`),
  get: (id: UUID) => api.get<QualityJob>(`/quality/jobs/${enc(id)}`),
  cancel: (id: UUID) => api.post<QualityJob>(`/quality/jobs/${enc(id)}/cancel`),
  pause: (id: UUID) => api.post<QualityJob>(`/quality/jobs/${enc(id)}/pause`),
  resume: (id: UUID) => api.post<QualityJob>(`/quality/jobs/${enc(id)}/resume`),
  /** Confirm a ready preview (backup cleanup, storage optimization). */
  confirm: (id: UUID) => api.post<QualityJobAccepted>(`/quality/jobs/${enc(id)}/confirm`),
};

/** Query keys. Every Quality query lives under `["quality"]`; areas add theirs under it. */
export const qualityKeys = {
  all: ["quality"] as const,
  jobs: ["quality", "jobs"] as const,
  jobList: (params: QualityJobListParams) => ["quality", "jobs", "list", params] as const,
  job: (id: UUID) => ["quality", "jobs", "detail", id] as const,
  /** Everything about one recording (its section on the track page). */
  track: (trackId: UUID) => ["quality", "track", trackId] as const,
  overview: ["quality", "overview"] as const,
  candidates: ["quality", "candidates"] as const,
  reviews: ["quality", "reviews"] as const,
  backups: ["quality", "backups"] as const,
};
