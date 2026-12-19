/**
 * Sonara Insights (Phase 43): the calls of the pages about the library and the server (docs/API.md, "Insights"), and their
 * query keys, which sit under the roots of `../keys.ts` so realtime events reach them.
 * Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import { insightsKeys } from "../keys";
import { periodParts } from "../period";
import type { CompareTo, Period } from "../types";
import type {
  CheckStarted,
  LibraryDuplicates,
  LibraryHealth,
  LibraryItems,
  LibraryItemsQuery,
  LibraryQuality,
  LibraryRepair,
  LibraryStatistics,
  LibraryUse,
  LibraryUseByAnybody,
  OptimizationPage,
  PeriodPages,
  ReportedCharge,
  TwinKind,
  YourData,
} from "./types";

const BASE = "/insights";
export type PeriodPageKey = keyof PeriodPages;

/** A period as these pages take it: the same parts an address has. */
export function pageQuery(period: Period, compare: CompareTo | null): Record<string, string> {
  const parts = { ...periodParts(period), compare };
  return Object.fromEntries(Object.entries(parts).filter((e): e is [string, string] => e[1] !== null));
}

export const w3Api = {
  library: () => api.get<LibraryStatistics>(`${BASE}/library`),
  health: (days: number) => api.get<LibraryHealth>(`${BASE}/library/health`, { query: { days } }),
  items: (query: LibraryItemsQuery) => api.get<LibraryItems>(`${BASE}/library/items`, { query: { ...query } }),
  duplicates: (kind: TwinKind, offset = 0, limit = 25) => api.get<LibraryDuplicates>(`${BASE}/library/duplicates`, { query: { kind, limit, offset } }),
  use: () => api.get<LibraryUse>(`${BASE}/library/utilization`),
  useByAnybody: () => api.get<LibraryUseByAnybody>(`${BASE}/library/utilization/server`),
  check: () => api.post<CheckStarted>(`${BASE}/library/check`),
  quality: () => api.get<LibraryQuality>(`${BASE}/quality`),
  page: <K extends PeriodPageKey>(page: K, period: Period, compare: CompareTo | null) => api.get<PeriodPages[K]>(`${BASE}/${page}`, { query: pageQuery(period, compare) }),
  charges: () => api.get<{ items: ReportedCharge[] }>(`${BASE}/extensions/charges`),
  /** What is known about one's own plays, and what the checks of the numbers found. */
  data: () => api.get<YourData>(`${BASE}/data`),
  checkNumbers: () => api.post<CheckStarted>(`${BASE}/validation`),
  recalculate: () => api.post<CheckStarted>(`${BASE}/recount`),
  optimization: () => api.get<OptimizationPage>(`${BASE}/optimization`),
  /** What a repair does, through the route it names. */
  repair: (repair: LibraryRepair, trackIds: readonly string[] = []) => api.post<unknown>(repair.path, repair.kind === "tracks" ? { ...repair.body, track_ids: trackIds } : repair.body),
};

export const w3Keys = {
  library: [...insightsKeys.library, "contents"] as const,
  health: (days: number) => [...insightsKeys.library, "health", days] as const,
  items: (query: LibraryItemsQuery) => [...insightsKeys.library, "items", query] as const,
  duplicates: (kind: TwinKind) => [...insightsKeys.library, "duplicates", kind] as const,
  /** What somebody plays changes with their plays, not when the library is counted. */
  use: [...insightsKeys.numbers, "library-use"] as const,
  useByAnybody: [...insightsKeys.library, "use-by-anybody"] as const,
  quality: [...insightsKeys.library, "quality"] as const,
  page: (page: PeriodPageKey, period: Period, compare: CompareTo | null) => [...(page === "devices" ? insightsKeys.numbers : insightsKeys.server), page, period, compare] as const,
  optimization: [...insightsKeys.server, "optimization"] as const,
  charges: [...insightsKeys.server, "charges"] as const,
  data: insightsKeys.data,
};
