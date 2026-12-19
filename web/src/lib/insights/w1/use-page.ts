"use client";

/**
 * Sonara Insights (Phase 43), W1: one page's answer. While another period loads, the numbers from before stay
 * (`refreshing`); when newer ones can't be had, the last ones stay too (`error` with `data`) and the shell says from when
 * they are.
 */
import { keepPreviousData, useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { retryInsights, tooHeavy } from "../api";
import type { CompareTo, FilterNode, Period } from "../types";
import { listeningApi, listeningKeys, type PageAsk } from "./api";
import { NOT_HERE, notHere } from "./offline";

export interface PageAnswer<T> {
  data: T | undefined;
  /** The shown answer is for another question and is being replaced. */
  refreshing: boolean;
  error: unknown;
  /** Counting it takes longer than a page may wait. */
  heavy: boolean;
  retry: () => void;
}

/** The address' part of a question; null while it isn't known yet. */
export function askOf(view: { ask: { period: Period; compare: CompareTo | null; filters: FilterNode | null } | null }): PageAsk | null {
  return view.ask && { period: view.ask.period, compare: view.ask.compare, filters: view.ask.filters };
}

export function usePage<T>(key: readonly unknown[], load: ((signal: AbortSignal) => Promise<T>) | null, { keep = true }: { keep?: boolean } = {}): PageAnswer<T> {
  const asked = useQuery({
    queryKey: key,
    queryFn: ({ signal }) => load!(signal),
    enabled: load !== null,
    staleTime: 60_000,
    retry: retryInsights,
    placeholderData: keep ? keepPreviousData : undefined,
  });
  // Without a connection there's nothing to wait for, and the numbers of another period would stay as if they were this one's.
  if (notHere(asked)) return { data: undefined, refreshing: false, error: NOT_HERE, heavy: false, retry: () => void asked.refetch() };
  return { data: asked.data, refreshing: asked.isPlaceholderData, error: asked.error, heavy: tooHeavy(asked.error) !== null, retry: () => void asked.refetch() };
}

export const useOverview = (ask: PageAsk | null) => usePage(listeningKeys.overview(ask), ask && ((signal) => listeningApi.overview(ask, signal)));

export const useRanking = (kind: string, ask: PageAsk | null, order = "plays", limit = 10) =>
  usePage(listeningKeys.ranking(kind, ask, order, limit), ask && ((signal) => listeningApi.ranking(kind, ask, { order, limit }, signal)));

export interface PagedAnswer<T> extends PageAnswer<T> {
  /** Every page that was loaded; the first has the totals. `data` is the first. */
  pages: T[];
  /** null: there are no more. */
  more: { load: () => void; loading: boolean; error: unknown } | null;
}

/** With more pages than this on the screen a list no longer follows new plays by itself: every page would be read again. */
const FOLLOWED = 5;

/** Lists that are read a page at a time, by the cursor each page names. */
export function usePages<T extends { next_cursor: string | null }>(key: readonly unknown[], load: ((cursor: string | null, signal: AbortSignal) => Promise<T>) | null): PagedAnswer<T> {
  const asked = useInfiniteQuery({
    queryKey: key,
    queryFn: ({ pageParam, signal }) => load!(pageParam, signal),
    initialPageParam: null as string | null,
    getNextPageParam: (last: T) => last.next_cursor,
    enabled: (query) => load !== null && (query.state.data?.pages.length ?? 0) <= FOLLOWED,
    staleTime: 60_000,
    retry: retryInsights,
    placeholderData: keepPreviousData,
  });
  const lost = notHere(asked);
  const pages = lost ? [] : (asked.data?.pages ?? []);
  return {
    data: pages[0],
    pages,
    refreshing: asked.isPlaceholderData,
    error: lost ? NOT_HERE : pages.length ? null : asked.error,
    heavy: tooHeavy(asked.error) !== null,
    retry: () => void asked.refetch(),
    // Without a connection the next page waits for one: said as an error, with the button to ask again.
    more: asked.hasNextPage && !asked.isPlaceholderData ? { load: () => void asked.fetchNextPage(), loading: asked.isFetchingNextPage, error: asked.isPaused ? NOT_HERE : asked.isFetchNextPageError ? asked.error : null } : null,
  };
}
