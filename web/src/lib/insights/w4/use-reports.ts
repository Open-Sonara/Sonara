"use client";

/** Sonara Insights (Phase 43, 58.38): the queries of reports, their runs and who gets them. */
import { type QueryClient, queryOptions, useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { errorMessage } from "@/lib/api/errors";
import { insightsApi, retryInsights } from "../api";
import { insightsKeys } from "../keys";
import { reportsApi } from "./api";
import { rememberNames } from "./names";
import type { Report, ReportRunSummary, RunStatus } from "./types";

const runsKey = [...insightsKeys.reports, "runs"] as const;

export const runActive = (run: { status: RunStatus }): boolean => run.status === "queued" || run.status === "running";

export function useReports(enabled = true) {
  return useQuery({
    queryKey: insightsKeys.reports,
    queryFn: reportsApi.list,
    staleTime: 30_000,
    retry: retryInsights,
    enabled,
    // While one is being made the list says so; events say when it's done, and this where they don't get through
    refetchInterval: (query) => (query.state.data?.items.some((r) => r.last_run && runActive(r.last_run)) ? 4000 : false),
  });
}

export function reportOptions(id: string) {
  return queryOptions({
    queryKey: insightsKeys.report(id),
    queryFn: async () => {
      const found = await reportsApi.get(id);
      rememberNames(found.labels);
      return found;
    },
    staleTime: 30_000,
    retry: retryInsights,
    refetchInterval: (query) => (query.state.data?.last_run && runActive(query.state.data.last_run) ? 3000 : false),
  });
}

export const useReport = (id: string) => useQuery(reportOptions(id));

/** A report as an answer gave it: shown at once, and the list asked again. */
export function keepReport(client: QueryClient, report: Report) {
  rememberNames(report.labels);
  client.setQueryData(insightsKeys.report(report.id), report);
  void client.invalidateQueries({ queryKey: insightsKeys.reports, exact: true });
}

export function forgetReport(client: QueryClient, id: string) {
  // Its page may still be leaving: it isn't asked for now, only when somebody comes back to it
  const ofIt = (key: readonly unknown[]) => key.some((part) => part !== null && typeof part === "object" && "report" in part && part.report === id);
  void client.invalidateQueries({ queryKey: insightsKeys.report(id), refetchType: "none" });
  void client.invalidateQueries({ queryKey: insightsKeys.reports, exact: true });
  void client.invalidateQueries({ queryKey: runsKey, predicate: (query) => ofIt(query.queryKey), refetchType: "none" });
  void client.invalidateQueries({ queryKey: runsKey, predicate: (query) => !ofIt(query.queryKey) });
}

export function useReportTemplates(enabled = true) {
  return useQuery({ queryKey: [...insightsKeys.vocabulary, "report-templates"], queryFn: reportsApi.templates, staleTime: 10 * 60_000, retry: retryInsights, select: (d) => d.items, enabled });
}

/** Runs, the latest first: of one report, or everything somebody has (`{}`). */
export function useRuns(of: { report?: string; dashboard?: string }, limit = 10) {
  return useInfiniteQuery({
    queryKey: [...runsKey, of, limit],
    queryFn: ({ pageParam }) => reportsApi.runs({ ...of, limit, ...(pageParam ? { cursor: pageParam } : {}) }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
    staleTime: 30_000,
    retry: retryInsights,
    refetchInterval: (query) => (query.state.data?.pages.some((p) => p.items.some(runActive)) ? 3000 : false),
  });
}

export function useRun(id: string) {
  return useQuery({
    queryKey: [...runsKey, "one", id],
    queryFn: () => reportsApi.run(id),
    staleTime: 60_000,
    retry: retryInsights,
    refetchInterval: (query) => (query.state.data && runActive(query.state.data) ? 1500 : false),
  });
}

/** How far a run is, while it's made. */
export function useRunJob(id: string | null) {
  return useQuery({ queryKey: [...insightsKeys.jobs, id], queryFn: () => insightsApi.job(id!), enabled: id !== null, refetchInterval: 1500, retry: false });
}

/** Everything about runs again: after one began, was kept or deleted. `gone`: the one that isn't there any more. */
export function refreshRuns(client: QueryClient, report?: string | null, gone?: string) {
  void client.invalidateQueries({ queryKey: runsKey, predicate: (query) => gone === undefined || query.queryKey.at(-1) !== gone });
  // Its page may still be leaving: it isn't asked for now, only when somebody comes back to it
  if (gone) void client.invalidateQueries({ queryKey: [...runsKey, "one", gone], refetchType: "none" });
  void client.invalidateQueries({ queryKey: insightsKeys.reports, exact: true });
  if (report) void client.invalidateQueries({ queryKey: insightsKeys.report(report), exact: true });
}

/** Makes a report now. */
export function useStartReport(onStarted?: (run: ReportRunSummary) => void) {
  const client = useQueryClient();
  return useMutation({
    mutationFn: ({ id, deliver = false, notify = false }: { id: string; deliver?: boolean; notify?: boolean }) => reportsApi.start(id, { deliver, notify }),
    onSuccess: ({ run }) => {
      refreshRuns(client, run.report_id);
      onStarted?.(run);
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t start making it.")),
  });
}

export function useRunChange(run: Pick<ReportRunSummary, "id" | "report_id" | "title">, onGone?: () => void) {
  const client = useQueryClient();
  const keep = useMutation({
    mutationFn: (on: boolean) => reportsApi.keepRun(run.id, on),
    onSuccess: (next) => {
      refreshRuns(client, run.report_id);
      toast.success(next.keep ? "It stays until you delete it" : "It goes with the older ones");
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t change this.")),
  });
  const remove = async () => {
    try {
      await reportsApi.removeRun(run.id);
    } catch (error) {
      toast.error(errorMessage(error, "Couldn’t delete it."));
      throw error;
    }
    onGone?.();
    refreshRuns(client, run.report_id, run.id);
    toast.success("Deleted");
  };
  return { keep, remove };
}
