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
import type { HeatmapAnswer, HistoryAnswer, OverviewAnswer, RankingAnswer, SessionAnswer, SessionComparison, SessionOrder, SessionsAnswer } from "./types";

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

export const HISTORY_PAGE = 50;
export const SESSIONS_PAGE = 30;
/** As many sessions as can be put side by side. */
export const MOST_COMPARED = 4;

export const listeningApi = {
  overview: (ask: PageAsk, signal?: AbortSignal) => api.get<OverviewAnswer>(`${BASE}/overview`, { query: asked(ask), signal }),
  ranking: (kind: string, ask: PageAsk, more: { order?: string; limit?: number; offset?: number } = {}, signal?: AbortSignal) =>
    api.get<RankingAnswer>(`${BASE}/rankings/${kind}`, { query: { ...asked(ask), ...more }, signal }),
  heatmap: (kind: string, metric: string, ask: PageAsk, signal?: AbortSignal) => api.get<HeatmapAnswer>(`${BASE}/heatmap`, { query: { ...asked(ask, false), kind, metric }, signal }),
  history: (ask: PageAsk, q: string, cursor: string | null, signal?: AbortSignal) =>
    api.get<HistoryAnswer>(`${BASE}/history`, { query: { ...asked(ask, false), q, cursor, limit: HISTORY_PAGE }, signal }),
  sessions: (ask: PageAsk, order: SessionOrder, cursor: string | null, signal?: AbortSignal) =>
    api.get<SessionsAnswer>(`${BASE}/sessions`, { query: { ...asked(ask, false), order, cursor, limit: SESSIONS_PAGE }, signal }),
  session: (id: UUID, signal?: AbortSignal) => api.get<SessionAnswer>(`${BASE}/sessions/${id}`, { signal }),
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
  /** Parts of the old Statistics page that have no page of their own in Insights. */
  statistics: (part: string, period: unknown) => [...root, "statistics", part, period] as const,
};
