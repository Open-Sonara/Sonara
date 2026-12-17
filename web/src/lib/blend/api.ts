/**
 * Sonara Blend (Phase 42): the foundation's `/api/v1/blends` calls. Each web builder adds the calls of their own pages in
 * their own module, with keys under the roots in `./keys.ts`.
 * Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import { isApiError } from "@/lib/api/errors";
import type { ISODateTime, UUID } from "@/lib/api/types";
import type { BlendPlaylist } from "./items";
import type { BlendCreate, BlendDetail, BlendJob, BlendOptions, BlendPage, BlendPreferences, BlendUpdate } from "./types";

const BASE = "/blends";

export type BlendListStatus = "open" | "archived" | "all";

export const blendsApi = {
  list: ({ status, limit, cursor }: { status?: BlendListStatus; limit?: number; cursor?: string | null } = {}) =>
    api.get<BlendPage>(BASE, { query: { status, limit, cursor: cursor ?? undefined } }),
  get: (id: UUID) => api.get<BlendDetail>(`${BASE}/${id}`),
  create: (body: BlendCreate) => api.post<BlendDetail>(BASE, body),
  update: (id: UUID, body: BlendUpdate) => api.patch<BlendDetail>(`${BASE}/${id}`, body),
  remove: (id: UUID) => api.delete<void>(`${BASE}/${id}`),
  archive: (id: UUID) => api.post<BlendDetail>(`${BASE}/${id}/archive`),
  restore: (id: UUID, expiresAt?: ISODateTime) => api.post<BlendDetail>(`${BASE}/${id}/restore`, expiresAt ? { expires_at: expiresAt } : {}),
  /** The whole playlist as it stands, as you may hear it (`snapshot` null before the first one). */
  tracks: (id: UUID) => api.get<BlendPlaylist>(`${BASE}/${id}/tracks`),
  options: () => api.get<BlendOptions>(`${BASE}/options`),
  preferences: () => api.get<BlendPreferences>(`${BASE}/preferences`),
  savePreferences: (changes: Partial<BlendPreferences>) => api.put<BlendPreferences>(`${BASE}/preferences`, changes),
  jobs: (id: UUID, limit?: number) => api.get<{ items: BlendJob[] }>(`${BASE}/${id}/jobs`, { query: { limit } }),
  cancelJob: (id: UUID, jobId: UUID) => api.post<BlendJob>(`${BASE}/${id}/jobs/${jobId}/cancel`),
};

/** Whether `error` says that Blend is turned off for the server (409 `blends_disabled`). */
export function blendsOff(error: unknown): boolean {
  return isApiError(error) && error.code === "blends_disabled";
}

/** Query retries: twice for a network or server failure, never for a refusal (a 4xx), which asking again won't change. */
export function retryBlends(failures: number, error: unknown): boolean {
  if (isApiError(error) && error.status >= 400 && error.status < 500) return false;
  return failures < 2;
}
