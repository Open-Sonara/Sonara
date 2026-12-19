/**
 * Sonara Insights (Phase 43), W1: the calls of the pages about listening, and their query keys. What rests on plays sits
 * under `insightsKeys.numbers`, so it's fetched again when newer plays were counted (`../realtime.ts`).
 * Not desktop-synced; no `next/*` imports.
 */
import { api } from "@/lib/api/client";
import type { UUID } from "@/lib/api/types";
import { insightsKeys } from "../keys";
import { periodParts } from "../period";
import type { CompareTo, FilterNode, Period } from "../types";
import type { Diversity, HeatmapAnswer, HistoryAnswer, HistoryDeletion, HistorySelection, NewArtists, OverviewAnswer, RankingAnswer, SessionAnswer, SessionComparison, SessionOrder, SessionsAnswer, SongVersions } from "./types";

/** What a page asks with. Without `compare` the server compares with the period before, so "not compared" is said. */
export interface PageAsk {
  period: Period;
  compare?: CompareTo | null;
  filters?: FilterNode | null;
}

const BASE = "/insights";

function asked({ period, compare, filters }: PageAsk, compares = true) {
  const { period: name, from, to } = periodParts(period);
  return { period: name, from, to, ...(compares ? { compare: compare ?? "none" } : {}), filter: filters ? JSON.stringify(filters) : null };
}

function unfiltered({ period, compare }: PageAsk) {
  const { period: name, from, to } = periodParts(period);
  return { period: name, from, to, compare };
}

export const HISTORY_PAGE = 50;
export const SESSIONS_PAGE = 30;
/** As many sessions as can be put side by side. */
export const MOST_COMPARED = 4;

export const listeningApi = {
  overview: (ask: PageAsk, signal?: AbortSignal) => api.get<OverviewAnswer>(`${BASE}/overview`, { query: asked(ask), signal }),
  ranking: (kind: string, ask: PageAsk, more: { order?: string; limit?: number; offset?: number } = {}, signal?: AbortSignal) =>
    api.get<RankingAnswer>(`${BASE}/rankings/${kind}`, { query: { ...asked(ask), ...more }, signal }),
  heatmap: (kind: string, metric: string, ask: PageAsk, signal?: AbortSignal) => api.get<HeatmapAnswer>(`${BASE}/heatmap`, { query: { ...asked(ask, false), kind, metric }, signal }),
  history: (ask: PageAsk, q: string, cursor: string | null, signal?: AbortSignal, limit = HISTORY_PAGE) =>
    api.get<HistoryAnswer>(`${BASE}/history`, { query: { ...asked(ask, false), q, cursor, limit }, signal }),
  /** What deleting these plays would take. Nothing is changed. */
  previewRemoval: (plays: HistorySelection, signal?: AbortSignal) => api.get<HistoryDeletion>("/me/history/preview", { query: { ...plays }, signal }),
  /** `confirm`: the `events` of the preview; 409 when more would go by now. */
  removePlays: (plays: HistorySelection, confirm: number) => api.delete<HistoryDeletion>("/me/history", { query: { ...plays, confirm } }),
  sessions: (ask: PageAsk, order: SessionOrder, cursor: string | null, signal?: AbortSignal) =>
    api.get<SessionsAnswer>(`${BASE}/sessions`, { query: { ...asked(ask, false), order, cursor, limit: SESSIONS_PAGE }, signal }),
  session: (id: UUID, signal?: AbortSignal) => api.get<SessionAnswer>(`${BASE}/sessions/${id}`, { signal }),
  /** These three are about all of somebody's listening: they take no filter. */
  newArtists: (ask: PageAsk, signal?: AbortSignal) => api.get<NewArtists>(`${BASE}/discovery`, { query: unfiltered(ask), signal }),
  diversity: (ask: PageAsk, signal?: AbortSignal) => api.get<Diversity>(`${BASE}/taste/diversity`, { query: unfiltered({ ...ask, compare: null }), signal }),
  songVersions: (ask: PageAsk, signal?: AbortSignal) => api.get<SongVersions>(`${BASE}/taste/versions`, { query: unfiltered({ ...ask, compare: null }), signal }),
  compareSessions: (ids: readonly UUID[], signal?: AbortSignal) => api.get<SessionComparison>(`${BASE}/sessions/compare`, { query: { ids }, signal }),
};

const root = insightsKeys.numbers;

export const listeningKeys = {
  overview: (ask: PageAsk | null) => [...root, "overview", ask] as const,
  ranking: (kind: string, ask: PageAsk | null, order?: string, limit?: number) => [...root, "ranking", kind, ask, order ?? null, limit ?? null] as const,
  heatmap: (kind: string, metric: string, ask: PageAsk | null) => [...root, "heatmap", kind, metric, ask] as const,
  histories: [...root, "history"] as const,
  history: (ask: PageAsk | null, q: string) => [...root, "history", ask, q] as const,
  sessions: (ask: PageAsk | null, order: SessionOrder) => [...root, "sessions", ask, order] as const,
  session: (id: UUID) => [...root, "session", id] as const,
  sessionComparison: (ids: readonly UUID[]) => [...root, "session-comparison", ids] as const,
  recent: [...root, "recent"] as const,
  /** Parts of the overview that other pages have in full. */
  part: (part: string, ask: unknown) => [...root, "overview-part", part, ask] as const,
};
