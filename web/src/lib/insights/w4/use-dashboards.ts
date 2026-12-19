"use client";

/** Sonara Insights (Phase 43, 58.35): the queries of dashboards, their widgets and the ready-made ones. */
import { type QueryClient, queryOptions, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect } from "react";
import { toast } from "sonner";
import { errorMessage } from "@/lib/api/errors";
import { insightsApi, retryInsights } from "../api";
import { countInBackground } from "../background";
import { insightsKeys } from "../keys";
import type { InsightsQuery } from "../types";
import { dashboardsApi, jobActive } from "./api";
import { askKey } from "./dashboard";
import { rememberNames } from "./names";
import type { Dashboard, Widget, WidgetAnswer } from "./types";
import { fetchWidget, type PageFrame, type WidgetAsk } from "./widget-answers";

export function useDashboards(enabled = true) {
  return useQuery({ queryKey: insightsKeys.dashboards, queryFn: dashboardsApi.list, staleTime: 30_000, retry: retryInsights, enabled });
}

export function dashboardOptions(id: string) {
  return queryOptions({
    queryKey: insightsKeys.dashboard(id),
    queryFn: async () => {
      const found = await dashboardsApi.get(id);
      rememberNames(found.labels);
      return found;
    },
    staleTime: 30_000,
    retry: retryInsights,
  });
}

export const useDashboard = (id: string) => useQuery(dashboardOptions(id));

/** A dashboard as an answer gave it: shown at once, and the list asked again. */
export function keepDashboard(client: QueryClient, dashboard: Dashboard) {
  rememberNames(dashboard.labels);
  client.setQueryData(insightsKeys.dashboard(dashboard.id), dashboard);
  void client.invalidateQueries({ queryKey: insightsKeys.dashboards, exact: true });
}

export function forgetDashboard(client: QueryClient, id: string) {
  // Its page may still be leaving: it isn't asked for now, only when somebody comes back to it
  void client.invalidateQueries({ queryKey: insightsKeys.dashboard(id), refetchType: "none" });
  void client.invalidateQueries({ queryKey: insightsKeys.dashboards, exact: true });
}

export function usePresets(enabled = true) {
  return useQuery({ queryKey: [...insightsKeys.vocabulary, "widgets"], queryFn: dashboardsApi.widgets, staleTime: 10 * 60_000, retry: retryInsights, select: (d) => d.items, enabled });
}

export function useDashboardTemplates(enabled = true) {
  return useQuery({ queryKey: [...insightsKeys.vocabulary, "dashboard-templates"], queryFn: dashboardsApi.templates, staleTime: 10 * 60_000, retry: retryInsights, select: (d) => d.items, enabled });
}

// --- one widget ---------------------------------------------------------------------------------------------------------

const WIDGETS = [...insightsKeys.numbers, "widgets"] as const;

/** Asked again without what the server remembers. */
const wanted = new Set<string>();

const widgetKey = (widget: Widget, frame: PageFrame) => [...WIDGETS, askKey(widget), JSON.stringify([frame.period, frame.compare, frame.filters])] as const;

/** Count these once more, whatever the server remembers. */
export async function refreshWidgets(client: QueryClient, widgets: readonly Widget[], frame: PageFrame): Promise<void> {
  await Promise.all(
    widgets
      .filter((w) => w.type !== "text")
      .map((w) => {
        const queryKey = widgetKey(w, frame);
        wanted.add(JSON.stringify(queryKey));
        return client.refetchQueries({ queryKey, exact: true });
      }),
  );
}

export interface WidgetState {
  answer: WidgetAnswer | undefined;
  /** Nothing to show yet, also while the server hasn't got to it or a module is still asked. */
  loading: boolean;
  /** What is shown is of the question before, or is being counted again. */
  refreshing: boolean;
  /** The request itself failed (not the widget: that is in `answer.error`). */
  error: unknown;
  retry: () => void;
  /** It takes too long while somebody waits: have it counted by a job. Undefined where that doesn't help. */
  countInBackground?: () => void;
  counting: boolean;
}

/** How long until a waiting widget is asked for again. */
function pause(answer: WidgetAnswer): number {
  const after = answer.error?.details?.retry_after_s;
  return typeof after === "number" ? Math.min(60, Math.max(1, after)) * 1000 : 1500;
}

export function useWidget({ dashboardId, widget, frame, saved, now }: Omit<WidgetAsk, "fresh">): WidgetState {
  const client = useQueryClient();
  const queryKey = widgetKey(widget, frame);
  const asked = useQuery({
    queryKey,
    queryFn: async () => {
      const found = await fetchWidget({ dashboardId, widget, frame, saved, now, fresh: wanted.delete(JSON.stringify(queryKey)) });
      rememberNames(found.result?.labels);
      return found;
    },
    enabled: widget.type !== "text",
    staleTime: 60_000,
    retry: retryInsights,
    placeholderData: (previous, before) => (before?.queryKey[3] === queryKey[3] ? previous : undefined),
    refetchInterval: (query) => (query.state.data?.state === "waiting" && !query.state.data.module?.job_id ? pause(query.state.data) : false),
  });
  const { refetch } = asked;
  const answer = asked.data;
  // A module's part is fetched by a job.
  const jobId = answer?.state === "waiting" ? (answer.module?.job_id ?? null) : null;
  const job = useQuery({
    queryKey: [...insightsKeys.jobs, jobId],
    queryFn: () => insightsApi.job(jobId!),
    enabled: jobId !== null,
    refetchInterval: (query) => (query.state.data && !jobActive(query.state.data) ? false : 2000),
  });
  const done = jobId !== null && job.data !== undefined && !jobActive(job.data);
  useEffect(() => {
    if (done) void refetch();
  }, [done, refetch]);

  const count = useMutation({
    mutationFn: (question: InsightsQuery) => countInBackground(question),
    onSuccess: () => void client.refetchQueries({ queryKey, exact: true }),
    onError: (error) => toast.error(errorMessage(error, "Couldn’t count this in the background.")),
  });
  const question = answer?.query;
  const canCount = answer?.error?.code === "query_too_heavy" && answer.error.details?.can_queue === true && question;
  const waiting = answer?.state === "waiting" && !answer.result && !answer.module?.blocks.length;
  return {
    answer,
    loading: widget.type !== "text" && !asked.isError && (answer === undefined || waiting),
    refreshing: asked.isPlaceholderData || (asked.isFetching && answer !== undefined && answer.state !== "waiting"),
    error: asked.error,
    retry: () => void refetch(),
    countInBackground: canCount ? () => count.mutate(question) : undefined,
    counting: count.isPending,
  };
}
