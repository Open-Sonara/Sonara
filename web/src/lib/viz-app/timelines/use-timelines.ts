"use client";

/**
 * Sonara Visualizer (Phase 44): what the timeline pages ask for. Keys sit under `vizKeys.timelines` and `vizKeys.analysis`,
 * so `visualizer.settings.updated {what: "timelines"}` and `visualizer.analysis.ready` reach them (`../realtime.ts`).
 * Not desktop-synced; no `next/*` imports.
 */
import { type QueryClient, useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import type { UUID } from "@/lib/api/types";
import { retryViz } from "../api";
import { vizKeys } from "../keys";
import { isPending, type TimelineQuery, timelinesApi, type TimelineSaved, type VizTimeline, type VizTimelineDetail } from "./api";

export const timelineKeys = {
  lists: [...vizKeys.timelines, "list"] as const,
  list: (query: TimelineQuery) => [...vizKeys.timelines, "list", query] as const,
  one: (id: UUID) => [...vizKeys.timelines, "one", id] as const,
  forTracks: (ids: readonly UUID[]) => [...vizKeys.timelines, "for-track", ids.join(",")] as const,
  analysis: (trackId: UUID) => [...vizKeys.analysis, "editor", trackId] as const,
  proposals: (trackId: UUID) => [...vizKeys.analysis, "proposals", trackId] as const,
};

export function useTimelines(query: TimelineQuery) {
  return useInfiniteQuery({
    queryKey: timelineKeys.list(query),
    queryFn: ({ pageParam, signal }) => timelinesApi.list({ ...query, cursor: pageParam }, signal),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (page) => page.next_cursor ?? undefined,
    staleTime: 30_000,
    retry: retryViz,
  });
}

export function useTimeline(id: UUID | null) {
  return useQuery({
    queryKey: timelineKeys.one(id ?? ""),
    queryFn: ({ signal }) => timelinesApi.get(id!, signal),
    enabled: id !== null,
    staleTime: 30_000,
    retry: retryViz,
  });
}

/** Keeps a saved timeline where pages read it, and lets the lists ask again. */
export function rememberSaved(queryClient: QueryClient, timeline: VizTimelineDetail) {
  queryClient.setQueryData(timelineKeys.one(timeline.id), timeline);
  void queryClient.invalidateQueries({ queryKey: timelineKeys.lists });
  void queryClient.invalidateQueries({ queryKey: [...vizKeys.timelines, "for-track"] });
}

/** Changes that are only a switch or a name (the list's own buttons). The editor saves the document itself. */
export function useChangeTimeline() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ timeline, changes }: { timeline: Pick<VizTimeline, "id" | "version">; changes: { enabled?: boolean; visibility?: "private" | "server"; name?: string } }) =>
      timelinesApi.update(timeline.id, { version: timeline.version, ...changes }),
    onSuccess: (saved: TimelineSaved) => rememberSaved(queryClient, saved.timeline),
  });
}

export function useDeleteTimeline() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (id: UUID) => timelinesApi.delete(id),
    onSuccess: (_, id) => {
      queryClient.removeQueries({ queryKey: timelineKeys.one(id) });
      void queryClient.invalidateQueries({ queryKey: vizKeys.timelines });
    },
  });
}

export function useCopyTimeline() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ id, name }: { id: UUID; name?: string }) => timelinesApi.copy(id, name),
    onSuccess: (saved) => rememberSaved(queryClient, saved.timeline),
  });
}

/**
 * The song's stored analysis for drawing and snapping. While it is being made (202) it asks again after the time the server
 * says (and at once when `visualizer.analysis.ready` arrives, which makes this key stale).
 */
export function useEditorAnalysis(trackId: UUID | null, enabled = true) {
  return useQuery({
    queryKey: timelineKeys.analysis(trackId ?? ""),
    queryFn: ({ signal }) => timelinesApi.analysis(trackId!, signal),
    enabled: enabled && trackId !== null,
    staleTime: 10 * 60_000,
    retry: retryViz,
    refetchInterval: (query) => {
      const data = query.state.data;
      return data && isPending(data) && data.state === "preparing" ? Math.max(1500, Math.min(15_000, data.retry_after_ms)) : false;
    },
  });
}

/** The server's proposed markers (nothing is saved). */
export function useProposals(trackId: UUID | null, enabled = true) {
  return useQuery({
    queryKey: timelineKeys.proposals(trackId ?? ""),
    queryFn: () => timelinesApi.proposals(trackId!),
    enabled: enabled && trackId !== null,
    staleTime: 10 * 60_000,
    retry: retryViz,
    refetchInterval: (query) => {
      const data = query.state.data;
      return data && isPending(data) && data.state === "preparing" ? Math.max(1500, Math.min(15_000, data.retry_after_ms)) : false;
    },
  });
}
