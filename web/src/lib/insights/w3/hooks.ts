/**
 * Sonara Insights (Phase 43): the questions of the pages about the library and the server.
 * Not desktop-synced; no `next/*` imports.
 */
import { keepPreviousData, useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { tracksApi } from "@/lib/api/endpoints";
import type { ApiTrack } from "@/lib/api/types";
import { insightsApi, retryInsights } from "../api";
import { insightsKeys } from "../keys";
import type { CompareTo, InsightsItem, InsightsItems, Period } from "../types";
import { type PeriodPageKey, w3Api, w3Keys } from "./api";
import type { Counted, LibraryHealth, LibraryItems, LibraryItemsQuery, LibraryQuality, LibraryStatistics, LibraryUseByAnybody, TracksRequest, TwinKind } from "./types";

/** While a job counts the library: how often to ask how far it is (it tells when it's done, too). */
const COUNTING_MS = 30_000;

function counted<T extends Counted>(queryKey: readonly unknown[], queryFn: () => Promise<T>, enabled = true) {
  return {
    queryKey,
    queryFn,
    enabled,
    staleTime: 60_000,
    retry: retryInsights,
    refetchInterval: (query: { state: { data?: T } }) => (query.state.data?.counting || query.state.data?.state === "counting" ? COUNTING_MS : false),
  };
}

export const useLibraryContents = () => useQuery(counted<LibraryStatistics>(w3Keys.library, w3Api.library));
/** `days`: how much of the score's past. */
export const useLibraryHealth = (days: number) => useQuery({ ...counted<LibraryHealth>(w3Keys.health(days), () => w3Api.health(days)), placeholderData: keepPreviousData });
export const useLibraryQuality = () => useQuery(counted<LibraryQuality>(w3Keys.quality, w3Api.quality));
export const useLibraryUse = () => useQuery({ queryKey: w3Keys.use, queryFn: w3Api.use, staleTime: 60_000, retry: retryInsights });
export const useLibraryUseByAnybody = (enabled: boolean) => useQuery(counted<LibraryUseByAnybody>(w3Keys.useByAnybody, w3Api.useByAnybody, enabled));
/** What modules say storage providers charged. */
export const useReportedCharges = (enabled: boolean) => useQuery({ queryKey: w3Keys.charges, queryFn: w3Api.charges, staleTime: 60_000, retry: retryInsights, enabled });
export const useOptimization = (enabled: boolean) => useQuery({ queryKey: w3Keys.optimization, queryFn: w3Api.optimization, staleTime: 60_000, retry: retryInsights, enabled });

/** One of the pages with a period: all its sections at once. While another period loads, the one before stays. */
export function usePeriodPage<K extends PeriodPageKey>(page: K, ask: { period: Period; compare: CompareTo | null } | null) {
  return useQuery({
    queryKey: w3Keys.page(page, ask?.period ?? { preset: "last_30" }, ask?.compare ?? null),
    queryFn: () => w3Api.page(page, ask!.period, ask!.compare),
    enabled: ask !== null,
    staleTime: 60_000,
    retry: retryInsights,
    placeholderData: keepPreviousData,
  });
}

/** Count the library again: a job; its end makes the library's pages fetch again. */
export function useCheckAgain() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: w3Api.check,
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: insightsKeys.library }),
  });
}

const ACTIVE: ReadonlySet<string> = new Set(["queued", "running", "waiting"]);

/** What is known about one's own plays; asked again while a job is checking or counting them. */
export const useYourData = () => useQuery({ queryKey: w3Keys.data, queryFn: w3Api.data, staleTime: 60_000, retry: retryInsights, refetchInterval: (query) => (query.state.data?.job ? 5_000 : false) });

/** A job one started here, until it has ended: how far it is, and what came of it. */
export function useStartedJob(id: string | null) {
  return useQuery({
    queryKey: [...insightsKeys.jobs, id],
    queryFn: () => insightsApi.job(id!),
    enabled: id !== null,
    retry: retryInsights,
    refetchInterval: (query) => (ACTIVE.has(query.state.data?.status ?? "queued") ? 2_000 : false),
  });
}

/** Check one's numbers now, or count all of them again: jobs, whose end makes the pages fetch again. */
export function useNumbersJob(kind: "check" | "recalculate") {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: kind === "check" ? w3Api.checkNumbers : w3Api.recalculate,
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: w3Keys.data }),
  });
}

/** One track in a list behind a number. `track` null: it isn't in the library any more, or wasn't asked for. */
export interface ListedTrack {
  key: string;
  trackId: string | null;
  track: ApiTrack | null;
  title: string;
  artist: string | null;
  album: string | null;
  size: number | null;
  plays: number | null;
  lastPlayed: string | null;
  /** What is wrong, where the track alone doesn't show it. */
  notes: string[];
  /** What else the answer knows of it (`values` of `POST /insights/items`). */
  values: Record<string, number | string | null>;
}

/** A page of such a list. `more`: what the request says besides its rows. */
export interface ListedPage<T> {
  rows: ListedTrack[];
  next_offset: number | null;
  total: number | null;
  more: T;
}

/** Where a list comes from. `bare`: only the ids are needed. */
export interface TrackSource<T> {
  key: readonly unknown[];
  load: (offset: number, limit: number, bare?: boolean) => Promise<ListedPage<T>>;
}

/** The tracks a check finds. */
export function checkSource(query: LibraryItemsQuery): TrackSource<LibraryItems> {
  return {
    key: w3Keys.items(query),
    load: async (offset, limit) => {
      const page = await w3Api.items({ ...query, limit, offset });
      const rows = page.items.map(
        (i): ListedTrack => ({ key: i.track.id, trackId: i.track.id, track: i.track, title: i.track.title, artist: null, album: null, size: i.size_bytes, plays: i.plays, lastPlayed: i.last_played_at, notes: i.notes, values: {} }),
      );
      return { rows, next_offset: page.next_offset, total: page.total, more: page };
    },
  };
}

/** `GET /tracks?ids=` takes this many. */
const AT_ONCE = 50;

async function tracksOf(items: readonly InsightsItem[]): Promise<Map<string, ApiTrack>> {
  const ids = [...new Set(items.flatMap((i) => i.track_id ?? []))];
  const parts = await Promise.all(Array.from({ length: Math.ceil(ids.length / AT_ONCE) }, (_, i) => tracksApi.byIds(ids.slice(i * AT_ONCE, (i + 1) * AT_ONCE))));
  return new Map(parts.flatMap((p) => p.items).map((t) => [t.id, t]));
}

const numberIn = (value: number | string | null | undefined) => (typeof value === "number" ? value : null);

/** The tracks behind a filter. `period` null: the data has none. */
export function filterSource(request: TracksRequest, period: Period | null): TrackSource<InsightsItems> {
  const asked = { ...request, ...(period ? { period } : {}) };
  return {
    key: [...insightsKeys.items(asked), "with-tracks"],
    load: async (offset, limit, bare = false) => {
      const page = await insightsApi.items({ ...asked, limit, offset });
      const found = bare ? new Map<string, ApiTrack>() : await tracksOf(page.items);
      const rows = page.items.map(
        (i): ListedTrack => ({
          key: i.key,
          trackId: i.track_id,
          track: (i.track_id && found.get(i.track_id)) || null,
          title: i.title ?? "Not known",
          artist: i.artist,
          album: i.album,
          size: numberIn(i.values.size),
          plays: numberIn(i.values.plays),
          lastPlayed: null,
          notes: [],
          values: i.values,
        }),
      );
      return { rows, next_offset: page.next_offset, total: page.total, more: page };
    },
  };
}

const LIST_PAGE = 50;

/** A list, a page at a time. */
export function useTrackPages<T>(source: TrackSource<T> | null) {
  return useInfiniteQuery({
    queryKey: source?.key ?? ["insights", "no-list"],
    queryFn: ({ pageParam }) => source!.load(pageParam, LIST_PAGE),
    initialPageParam: 0,
    getNextPageParam: (last) => last.next_offset,
    enabled: source !== null,
    staleTime: 30_000,
    retry: retryInsights,
  });
}

/** How many tracks of a long list are played at once, or go into a playlist made from it. */
export const GATHER_MOST = 500;
/** The server's largest page. */
const GATHER_PAGE = 200;

/** The first rows of a list, in its order: at most `most`. */
export async function gatherRows(load: TrackSource<unknown>["load"], bare: boolean, most = GATHER_MOST): Promise<ListedTrack[]> {
  const rows: ListedTrack[] = [];
  let offset: number | null = 0;
  while (offset !== null && rows.length < most) {
    const page: ListedPage<unknown> = await load(offset, Math.min(GATHER_PAGE, most - rows.length), bare);
    rows.push(...page.rows);
    // A page that leads to itself would go on for ever.
    offset = page.next_offset !== null && page.next_offset > offset ? page.next_offset : null;
  }
  return rows.slice(0, most);
}

export function useTwins(kind: TwinKind, enabled = true) {
  return useInfiniteQuery({
    queryKey: w3Keys.duplicates(kind),
    queryFn: ({ pageParam }) => w3Api.duplicates(kind, pageParam),
    initialPageParam: 0,
    getNextPageParam: (last) => last.next_offset,
    enabled,
    staleTime: 60_000,
    retry: retryInsights,
  });
}
