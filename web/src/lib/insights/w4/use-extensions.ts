"use client";

/**
 * Sonara Insights (Phase 43, 58.51): what installed modules add to Insights, and what somebody let each of them have.
 * Not desktop-synced; no `next/*` imports.
 */
import { type QueryClient, useQuery, useQueryClient } from "@tanstack/react-query";
import { retryInsights } from "../api";
import { insightsKeys } from "../keys";
import { useInsightsStatus } from "../use-insights";
import { extensionsApi } from "./api";
import type { InsightsExtension } from "./types";

const LIST = [...insightsKeys.extensions, "list"] as const;

/** Whether a number that was turned on waits for its module's first answer. */
export const isAwaited = (e: InsightsExtension): boolean => e.personal && e.allowed && e.available && e.kind === "metric" && e.computed_at === null && e.warning === null;

export function useExtensions(enabled = true) {
  return useQuery({
    queryKey: LIST,
    queryFn: extensionsApi.list,
    staleTime: 60_000,
    retry: retryInsights,
    refetchInterval: (query) => (query.state.data?.items.some(isAwaited) ? 5000 : false),
    enabled,
  });
}

/** Somebody's choice changed: its answer takes the old one's place, and what rests on it is asked again. */
export async function extensionChanged(client: QueryClient, id: string, changed: Partial<InsightsExtension>): Promise<void> {
  client.setQueryData<{ items: InsightsExtension[] }>(LIST, (list) => list && { items: list.items.map((e) => (e.id === id ? { ...e, ...changed } : e)) });
  await Promise.all([insightsKeys.extensions, insightsKeys.vocabulary, insightsKeys.dashboards, insightsKeys.numbers].map((queryKey) => client.invalidateQueries({ queryKey })));
}

const DAYS = 30;

/** The last 30 days, as the server counts days. */
export function lastDays(today: string): { from: string; to: string } {
  const first = new Date(`${today}T00:00:00Z`);
  first.setUTCDate(first.getUTCDate() - (DAYS - 1));
  return { from: first.toISOString().slice(0, 10), to: today };
}

/** What a module's widget or report says for the last 30 days; asked again by itself while the module is at work. */
export function useExtensionContent(extension: Pick<InsightsExtension, "module_id" | "key" | "id">) {
  const client = useQueryClient();
  const today = useInsightsStatus().data?.today;
  const span = today ? lastDays(today) : null;
  const queryKey = [...insightsKeys.extensions, "content", extension.id, span];
  const content = useQuery({
    queryKey,
    queryFn: () => extensionsApi.content(extension.module_id, extension.key, span!),
    enabled: span !== null,
    retry: retryInsights,
    refetchInterval: (query) => (query.state.data?.job_id ? 2000 : false),
  });
  const again = async () => {
    if (!span) return;
    await extensionsApi.refresh(extension.module_id, extension.key, span);
    await client.invalidateQueries({ queryKey });
  };
  return { content, again, days: DAYS };
}
