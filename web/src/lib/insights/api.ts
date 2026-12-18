/**
 * Sonara Insights (Phase 43): the foundation's `/api/v1/insights` calls (docs/API.md, "Insights"). Each web builder adds the
 * calls of their own pages in their own module, with keys under the roots in `./keys.ts`.
 * Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import { isApiError } from "@/lib/api/errors";
import type { UUID } from "@/lib/api/types";
import type {
  CompareRequest,
  FilterNode,
  InsightsComparison,
  InsightsItems,
  InsightsJob,
  InsightsPreferenceChanges,
  InsightsPreferences,
  InsightsQuery,
  InsightsResult,
  InsightsStatus,
  InsightsVocabulary,
  ItemsRequest,
  Methodology,
  SavedFilter,
  ShownList,
} from "./types";

const BASE = "/insights";

export const insightsApi = {
  status: () => api.get<InsightsStatus>(`${BASE}/status`),
  vocabulary: () => api.get<InsightsVocabulary>(`${BASE}/datasets`),
  methodology: () => api.get<Methodology>(`${BASE}/methodology`),
  query: <M extends string, D extends string>(query: InsightsQuery<M, D>, signal?: AbortSignal) => api.post<InsightsResult<M, D>>(`${BASE}/query`, query, { signal }),
  /** Have a job count it (422 `query_too_heavy` with `can_queue`). The same question again finds the job at work. */
  queue: (query: InsightsQuery) => api.post<{ job: InsightsJob }>(`${BASE}/query`, query, { query: { background: true } }),
  items: (request: ItemsRequest) => api.post<InsightsItems>(`${BASE}/items`, request),
  compare: (request: CompareRequest) => api.post<InsightsComparison>(`${BASE}/compare`, request),
  jobs: (kind?: string[], limit?: number) => api.get<{ items: InsightsJob[] }>(`${BASE}/jobs`, { query: { kind, limit } }),
  job: (id: UUID) => api.get<InsightsJob>(`${BASE}/jobs/${id}`),
  cancelJob: (id: UUID) => api.post<InsightsJob>(`${BASE}/jobs/${id}/cancel`),
  jobResult: <M extends string, D extends string>(id: UUID) => api.get<InsightsResult<M, D>>(`${BASE}/jobs/${id}/result`),
  preferences: () => api.get<InsightsPreferences>(`${BASE}/preferences`),
  savePreferences: (changes: InsightsPreferenceChanges) => api.put<InsightsPreferences>(`${BASE}/preferences`, changes),
  /** These lists were on the screen (`./use-shown.ts`). `recordings`: how many count as shown from now on. */
  shown: (lists: ShownList[], options: { keepalive?: boolean } = {}) => api.post<{ recordings: number }>(`${BASE}/offers/shown`, { lists }, options),
  filters: (dataset?: string) => api.get<{ items: SavedFilter[] }>(`${BASE}/filters`, { query: { dataset } }),
  createFilter: (body: { name: string; dataset: string; filters: FilterNode }) => api.post<SavedFilter>(`${BASE}/filters`, body),
  updateFilter: (id: UUID, body: { name?: string; filters?: FilterNode }) => api.patch<SavedFilter>(`${BASE}/filters/${id}`, body),
  removeFilter: (id: UUID) => api.delete<void>(`${BASE}/filters/${id}`),
};

/** Whether (and where) Insights is turned off: for the server, by the person, or neither (409 `insights_disabled`). */
export function insightsOff(error: unknown): "server" | "person" | null {
  if (!isApiError(error) || error.code !== "insights_disabled") return null;
  return error.details?.reason === "person" ? "person" : "server";
}

/** The question takes too long to wait for (422 `query_too_heavy`); `canQueue`: a job may count it. */
export function tooHeavy(error: unknown): { canQueue: boolean } | null {
  if (!isApiError(error) || error.code !== "query_too_heavy") return null;
  return { canQueue: error.details?.can_queue === true };
}

/** Query retries: twice for a network or server failure, never for a refusal (a 4xx), which asking again won't change. */
export function retryInsights(failures: number, error: unknown): boolean {
  if (isApiError(error) && error.status >= 400 && error.status < 500) return false;
  return failures < 2;
}
