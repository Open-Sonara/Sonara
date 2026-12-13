/**
 * Sonara Time Machine (Phase 41): the foundation's `/api/v1/timemachine` calls and the switch errors. Every query key
 * sits under a root in `timeMachineKeys` (`./realtime.ts`), so `timemachine.*` events refresh them. Each web builder
 * adds its own calls in its own module and keys under the same roots.
 * Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import { isApiError } from "@/lib/api/errors";
import type { UUID } from "@/lib/api/types";
import { timeMachineKeys } from "./realtime";
import type {
  AvailablePeriods,
  CoverageSummary,
  JobAccepted,
  JobPage,
  JobStatus,
  Overview,
  PeriodStatistics,
  ResolvedPeriod,
  Timeline,
  TimeMachineJob,
  TimeMachinePreferences,
} from "./types";

export { timeMachineKeys };

const BASE = "/timemachine";

export interface JobFilters {
  kind?: string;
  status?: JobStatus;
  active?: boolean;
  limit?: number;
  cursor?: string | null;
}

export interface TimelineQuery {
  zoom: "year" | "month" | "day";
  start?: string;
  end?: string;
  markers?: string[];
}

export const timeMachineApi = {
  preferences: () => api.get<TimeMachinePreferences>(`${BASE}/preferences`),
  savePreferences: (changes: Partial<TimeMachinePreferences>) => api.put<TimeMachinePreferences>(`${BASE}/preferences`, changes),
  overview: () => api.get<Overview>(`${BASE}/overview`),
  coverage: () => api.get<CoverageSummary>(`${BASE}/coverage`),
  periods: () => api.get<AvailablePeriods>(`${BASE}/periods`),
  /** One or more period specs (comma list, at most 6). */
  resolve: (specs: string) => api.get<{ items: ResolvedPeriod[] }>(`${BASE}/periods/resolve`, { query: { period: specs } }),
  statistics: (spec: string, top = 10) => api.get<PeriodStatistics>(`${BASE}/periods/statistics`, { query: { period: spec, top } }),
  timeline: ({ zoom, start, end, markers }: TimelineQuery) =>
    api.get<Timeline>(`${BASE}/timeline`, { query: { zoom, start, end, markers: markers?.length ? markers.join(",") : undefined } }),
  jobs: ({ kind, status, active, limit, cursor }: JobFilters = {}) =>
    api.get<JobPage>(`${BASE}/jobs`, { query: { kind, status, active: active || undefined, limit, cursor: cursor ?? undefined } }),
  job: (id: UUID) => api.get<TimeMachineJob>(`${BASE}/jobs/${id}`),
  cancelJob: (id: UUID) => api.post<TimeMachineJob>(`${BASE}/jobs/${id}/cancel`),
  /** Rebuild every month of your rollups (202: the job; reads stay correct meanwhile). */
  rebuild: () => api.post<JobAccepted>(`${BASE}/rebuild`),
};

/** Why Time Machine refused: off on this server, or turned off by the person (`409 timemachine_disabled`). */
export type DisabledReason = "server" | "person";

/** The reason when `error` is Time Machine's switch refusing, else null. */
export function disabledReason(error: unknown): DisabledReason | null {
  if (!isApiError(error) || error.code !== "timemachine_disabled") return null;
  return error.details?.reason === "server" ? "server" : "person";
}

/**
 * Query retries: twice for a network or server failure, never for a refusal (a 4xx: not found, a switch that's off,
 * a permission), which asking again won't change.
 */
export function retryUnlessDisabled(failures: number, error: unknown): boolean {
  if (isApiError(error) && error.status >= 400 && error.status < 500) return false;
  return disabledReason(error) === null && failures < 2;
}
