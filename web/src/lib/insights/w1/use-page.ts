"use client";

/**
 * Sonara Insights (Phase 43), W1: one page's answer. While another period loads, the numbers from before stay
 * (`refreshing`); when newer ones can't be had, the last ones stay too (`error` with `data`) and the shell says from when
 * they are.
 */
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { retryInsights, tooHeavy } from "../api";
import type { CompareTo, FilterNode, Period } from "../types";
import { listeningApi, listeningKeys, type PageAsk } from "./api";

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
  return { data: asked.data, refreshing: asked.isPlaceholderData, error: asked.error, heavy: tooHeavy(asked.error) !== null, retry: () => void asked.refetch() };
}

export const useOverview = (ask: PageAsk | null) => usePage(listeningKeys.overview(ask), ask && ((signal) => listeningApi.overview(ask, signal)));

export const useRanking = (kind: string, ask: PageAsk | null, order = "plays", limit = 10) =>
  usePage(listeningKeys.ranking(kind, ask, order, limit), ask && ((signal) => listeningApi.ranking(kind, ask, { order, limit }, signal)));
