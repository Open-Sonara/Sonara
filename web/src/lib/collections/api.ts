/** Sonara Collections (Phase 35): the `/api/v1/collections` client and its query keys. Not desktop-synced. */
import { api } from "@/lib/api/client";
import type { UUID } from "@/lib/api/types";
import type {
  Collection,
  CollectionConfig,
  CollectionDeleted,
  CollectionInput,
  CollectionJob,
  CollectionListParams,
  CollectionPage,
  CollectionPatch,
} from "./types";

const enc = encodeURIComponent;
const base = "/collections";

export function collectionQuery(params: object): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params) as [string, unknown][]) {
    if (value !== undefined && value !== null && value !== "") search.set(key, String(value));
  }
  const text = search.toString();
  return text ? `?${text}` : "";
}

export const collectionsApi = {
  config: () => api.get<CollectionConfig>(`${base}/config`),
  list: (params: CollectionListParams = {}) => api.get<CollectionPage>(`${base}${collectionQuery(params)}`),
  get: (id: UUID) => api.get<Collection>(`${base}/${enc(id)}`),
  create: (body: CollectionInput) => api.post<Collection>(base, body),
  update: (id: UUID, body: CollectionPatch) => api.patch<Collection>(`${base}/${enc(id)}`, body),
  remove: (id: UUID) => api.delete<CollectionDeleted>(`${base}/${enc(id)}`),
  archive: (id: UUID) => api.post<Collection>(`${base}/${enc(id)}/archive`),
  restore: (id: UUID) => api.post<Collection>(`${base}/${enc(id)}/restore`),
  pause: (id: UUID) => api.post<Collection>(`${base}/${enc(id)}/pause`),
  resume: (id: UUID) => api.post<Collection>(`${base}/${enc(id)}/resume`),
  jobs: (id: UUID) => api.get<{ items: CollectionJob[] }>(`${base}/${enc(id)}/jobs`),
  job: (jobId: UUID) => api.get<CollectionJob>(`/collection-jobs/${enc(jobId)}`),
  cancelJob: (jobId: UUID) => api.post<CollectionJob>(`/collection-jobs/${enc(jobId)}/cancel`),
};

export const collectionKeys = {
  all: ["collections"] as const,
  config: ["collections", "config"] as const,
  lists: ["collections", "list"] as const,
  list: (params: CollectionListParams) => ["collections", "list", params] as const,
  detail: (id: UUID) => ["collections", "detail", id] as const,
  jobs: (id: UUID) => ["collections", "jobs", id] as const,
};
