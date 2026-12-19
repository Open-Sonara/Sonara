/**
 * Sonara Insights (Phase 43), W2: the calls of the pages about what is played, taste, discovery and achievements, and their
 * query keys. Not desktop-synced; no `next/*` imports.
 */
import { api, type QueryValue } from "@/lib/api/client";
import type { UUID } from "@/lib/api/types";
import { filterText } from "../filters";
import { insightsKeys } from "../keys";
import { periodParts } from "../period";
import type { Period } from "../types";
import type {
  Achievements,
  AlbumPage,
  ArtistPage,
  ArtistsCompared,
  Discovery,
  PageAsk,
  Ranking,
  Recommendations,
  SoundAsk,
  TasteDiversity,
  TasteEvolution,
  TasteProfile,
  TasteSound,
  TasteVersions,
  TimeMachineLinks,
  TrackPage,
  UnfinishedAlbums,
  UnplayedFavorites,
  Weight,
} from "./types";

const BASE = "/insights";

/** The period, comparison and filter as a page's address asks for them. */
export function askQuery({ period, compare, filter }: PageAsk): Record<string, QueryValue> {
  return { ...(period ? periodParts(period) : {}), compare: compare ?? undefined, filter: filter ? (filterText(filter) ?? undefined) : undefined };
}

export interface RankingAsk extends PageAsk {
  kind: string;
  order: string;
  limit: number;
  offset: number;
  metrics: readonly string[];
}

const one = (id: string) => encodeURIComponent(id);

export const playedApi = {
  /** It compares with the period before unless it's told not to. */
  ranking: ({ kind, order, limit, offset, metrics, ...ask }: RankingAsk, signal?: AbortSignal) =>
    api.get<Ranking>(`${BASE}/rankings/${one(kind)}`, { query: { ...askQuery(ask), compare: ask.compare ?? "none", order, limit, offset, metric: [...metrics] }, signal }),
  artist: (id: string, ask: PageAsk) => api.get<ArtistPage>(`${BASE}/artists/${one(id)}`, { query: askQuery(ask) }),
  artists: (ids: readonly UUID[], ask: PageAsk) => api.get<ArtistsCompared>(`${BASE}/artists/compare`, { query: { ...askQuery(ask), ids: [...ids] } }),
  album: (id: string, ask: PageAsk) => api.get<AlbumPage>(`${BASE}/albums/${one(id)}`, { query: askQuery(ask) }),
  track: (key: string, ask: PageAsk) => api.get<TrackPage>(`${BASE}/tracks/${one(key)}`, { query: askQuery(ask) }),
  unfinished: (query: { order: string; limit: number; offset: number }) => api.get<UnfinishedAlbums>(`${BASE}/albums/unfinished`, { query }),
  unplayed: (query: { days?: number; order: string; limit: number; offset: number }) => api.get<UnplayedFavorites>(`${BASE}/tracks/unplayed-favorites`, { query }),
};

export const tasteApi = {
  profile: (ask: PageAsk) => api.get<TasteProfile>(`${BASE}/taste`, { query: askQuery(ask) }),
  /** Forget nothing, but look at nothing before `since` (default today). */
  reset: (since?: string) => api.post<{ since: string | null }>(`${BASE}/taste/reset`, since ? { since } : {}),
  undoReset: () => api.delete<{ since: string | null }>(`${BASE}/taste/reset`),
  evolution: (ask: PageAsk) => api.get<TasteEvolution>(`${BASE}/taste/evolution`, { query: askQuery(ask) }),
  diversity: (ask: PageAsk & { weight: Weight }) => api.get<TasteDiversity>(`${BASE}/taste/diversity`, { query: { ...askQuery(ask), weight: ask.weight } }),
  sound: (ask: PageAsk & { weight: Weight; sound: SoundAsk }) => api.get<TasteSound>(`${BASE}/taste/audio`, { query: { ...askQuery(ask), weight: ask.weight, ...ask.sound } }),
  versions: (ask: PageAsk & { weight: Weight }) => api.get<TasteVersions>(`${BASE}/taste/versions`, { query: { ...askQuery(ask), weight: ask.weight } }),
  timeMachine: (period: Period | null) => api.get<TimeMachineLinks>(`${BASE}/time-machine`, { query: askQuery({ period }) }),
  discovery: (ask: PageAsk) => api.get<Discovery>(`${BASE}/discovery`, { query: askQuery(ask) }),
  recommendations: (ask: PageAsk) => api.get<Recommendations>(`${BASE}/recommendations`, { query: askQuery(ask) }),
};

export const achievementsApi = {
  list: (query: { family?: string; cursor?: string; limit?: number }) => api.get<Achievements>(`${BASE}/achievements`, { query }),
  /** null: all of them. */
  seen: (ids: readonly UUID[] | null) => api.post<{ marked: number; unseen: number }>(`${BASE}/achievements/seen`, { ids }),
};

/** Under `insightsKeys.numbers`, so newer plays make them stale with everything else. */
export const playedKeys = {
  ranking: (ask: RankingAsk) => [...insightsKeys.numbers, "ranking", ask] as const,
  artist: (id: string, ask: PageAsk) => [...insightsKeys.numbers, "artist", id, ask] as const,
  artists: (ids: readonly string[], ask: PageAsk) => [...insightsKeys.numbers, "artists", ids, ask] as const,
  album: (id: string, ask: PageAsk) => [...insightsKeys.numbers, "album", id, ask] as const,
  track: (key: string, ask: PageAsk) => [...insightsKeys.numbers, "track", key, ask] as const,
  unfinished: (query: object) => [...insightsKeys.numbers, "unfinished-albums", query] as const,
  unplayed: (query: object) => [...insightsKeys.numbers, "unplayed-favorites", query] as const,
  taste: [...insightsKeys.numbers, "taste"] as const,
  tastePart: (part: string, ask: object) => [...insightsKeys.numbers, "taste", part, ask] as const,
  timeMachine: (period: Period | null) => [...insightsKeys.numbers, "time-machine", period] as const,
  discovery: (ask: PageAsk) => [...insightsKeys.numbers, "discovery", ask] as const,
  recommendations: (ask: PageAsk) => [...insightsKeys.numbers, "recommendations", ask] as const,
  achievements: (family: string | null) => [...insightsKeys.achievements, family] as const,
};
