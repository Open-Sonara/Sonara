"use client";

/**
 * Sonara Insights (Phase 43): asking questions from a page. `useInsightsQuery` answers one with its metrics and dimensions
 * typed, says which state it is in (`state`), and can have a question that takes too long counted in the background.
 */
import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { errorMessage } from "@/lib/api/errors";
import { insightsApi, insightsOff, retryInsights, tooHeavy } from "./api";
import { countInBackground } from "./background";
import { insightsKeys } from "./keys";
import { NOT_HERE, notHere } from "./w1/offline";
import type { CompareRequest, DatasetInfo, InsightsPreferenceChanges, InsightsQuery, InsightsResult, ItemsRequest } from "./types";

/** Where the person stands (`GET /insights/status`): their first play, time zone, default period. */
export function useInsightsStatus(enabled = true) {
  return useQuery({ queryKey: insightsKeys.status, queryFn: insightsApi.status, staleTime: 60_000, retry: retryInsights, enabled });
}

/** What can be asked (`GET /insights/datasets`). It changes only with the server's version, modules and your permissions. */
export function useInsightsVocabulary(enabled = true) {
  return useQuery({ queryKey: insightsKeys.vocabulary, queryFn: insightsApi.vocabulary, staleTime: 10 * 60_000, retry: retryInsights, enabled });
}

/** One dataset as you may use it; undefined while loading, null when it isn't there for you. */
export function useDataset(key: string): DatasetInfo | null | undefined {
  const vocabulary = useInsightsVocabulary().data;
  return vocabulary && (vocabulary.datasets.find((d) => d.key === key) ?? null);
}

export function useMethodology(enabled = true) {
  return useQuery({ queryKey: insightsKeys.methodology, queryFn: insightsApi.methodology, staleTime: 10 * 60_000, retry: retryInsights, enabled });
}

export type AnswerState =
  /** Nothing to ask yet (the question is null). */
  | "idle"
  | "loading"
  | "ready"
  /** It takes too long while you wait (`canQueue`: `countInBackground()` may help). */
  | "too_heavy"
  /** A job is counting it. */
  | "counting"
  /** Insights is off. */
  | "off"
  | "error";

export interface InsightsAnswer<M extends string = string, D extends string = string> {
  state: AnswerState;
  /** The answer; while a changed question loads, the one before (`refreshing`). */
  result: InsightsResult<M, D> | undefined;
  /** The shown answer is being replaced: draw it dimmed, with `aria-busy`. */
  refreshing: boolean;
  error: unknown;
  canQueue: boolean;
  countInBackground: () => void;
  retry: () => void;
}

/**
 * The answer to one question. `null` asks nothing. Answers are fetched again when newer plays were counted
 * (`insights.updated`); a question whose metrics or dimensions change never shows the answer of the other one.
 *
 *     const answer = useInsightsQuery({ dataset: "history_days", metrics: ["plays"], dimensions: ["day"], period });
 *     answer.result?.rows[0].values.plays.value
 */
export function useInsightsQuery<const M extends string, const D extends string = never>(query: InsightsQuery<M, D> | null): InsightsAnswer<M, D> {
  const queryClient = useQueryClient();
  const key = insightsKeys.query(query);
  const shape = query && JSON.stringify([query.dataset, query.metrics, query.dimensions ?? []]);
  const asked = useQuery({
    queryKey: key,
    queryFn: ({ signal }) => insightsApi.query(query as InsightsQuery<M, D>, signal),
    enabled: query !== null,
    staleTime: 60_000,
    retry: retryInsights,
    placeholderData: (previous, before) => {
      const then = before?.queryKey[3] as InsightsQuery | null | undefined;
      const same = then && JSON.stringify([then.dataset, then.metrics, then.dimensions ?? []]) === shape;
      return same ? keepPreviousData(previous) : undefined;
    },
  });
  const job = useMutation({
    mutationKey: ["insights", "count", key],
    mutationFn: (question: InsightsQuery<M, D>) => countInBackground(question),
    onSuccess: (result, question) => queryClient.setQueryData(insightsKeys.query(question), result),
    onError: (error) => toast.error(errorMessage(error, "Couldn’t count this in the background.")),
  });
  // Without a connection, and never asked before: there's nothing to wait for, nor an answer to another question to show.
  const lost = query !== null && notHere(asked);
  const heavy = tooHeavy(asked.error);
  // Newer numbers couldn't be had: the ones from before stay, and the center says from when they are.
  const older = asked.data !== undefined && !heavy && !insightsOff(asked.error);
  const counting = job.isPending && JSON.stringify(job.variables) === JSON.stringify(query);
  const state: AnswerState =
    query === null ? "idle" : lost ? "error" : asked.isSuccess || older ? "ready" : counting ? "counting" : asked.isPending ? "loading" : heavy ? "too_heavy" : insightsOff(asked.error) ? "off" : "error";
  return {
    state,
    result: lost ? undefined : asked.data,
    refreshing: asked.isPlaceholderData && !lost,
    error: lost ? NOT_HERE : asked.error,
    canQueue: heavy?.canQueue ?? false,
    countInBackground: () => {
      if (query && !job.isPending) job.mutate(query);
    },
    retry: () => void asked.refetch(),
  };
}

/** The recordings behind a row (`filters: both(page, row.drill)`); null asks nothing. */
export function useInsightsItems(request: ItemsRequest | null) {
  return useQuery({
    queryKey: insightsKeys.items(request),
    queryFn: () => insightsApi.items(request as ItemsRequest),
    enabled: request !== null,
    staleTime: 60_000,
    retry: retryInsights,
    placeholderData: keepPreviousData,
  });
}

export function useInsightsComparison(request: CompareRequest) {
  return useQuery({ queryKey: insightsKeys.compare(request), queryFn: () => insightsApi.compare(request), staleTime: 60_000, retry: retryInsights });
}

/** Your preferences; also there while Insights is off. */
export function useInsightsPreferences(enabled = true, staleTime?: number) {
  return useQuery({ queryKey: insightsKeys.preferences, queryFn: insightsApi.preferences, retry: retryInsights, enabled, staleTime });
}

/** Save some of them. Everything Insights shows may be different then, and the menu too when it was turned on or off. */
export function useSaveInsightsPreferences() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (changes: InsightsPreferenceChanges) => insightsApi.savePreferences(changes),
    onSuccess: (next, changes) => {
      queryClient.setQueryData(insightsKeys.preferences, next);
      void queryClient.invalidateQueries({ queryKey: insightsKeys.all });
      if ("enabled" in changes) void queryClient.invalidateQueries({ queryKey: ["workspace"] });
    },
  });
}
