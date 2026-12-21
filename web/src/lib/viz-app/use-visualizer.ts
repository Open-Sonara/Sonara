"use client";

/**
 * Sonara Visualizer (Phase 44): what several of its pages ask for: your settings, what this server offers, presets and what
 * you mark about them.
 * Not desktop-synced; no `next/*` imports.
 */
import { type QueryClient, useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { errorMessage } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import { retryViz, vizApi } from "./api";
import { vizKeys } from "./keys";
import type { MarkChanges, PresetQuery, PresetRef, VizPreset, VizSettingsAnswer, VizSettingsChanges } from "./types";

/** Your settings, and whether the Visualizer is on here. Works while it's off. */
export function useVizSettings(enabled = true) {
  return useQuery({ queryKey: vizKeys.settings, queryFn: vizApi.settings, staleTime: 60_000, retry: retryViz, enabled });
}

/** On for the server and for the person; undefined while it isn't known. */
export function vizIsOn(answer: VizSettingsAnswer | undefined): boolean | undefined {
  return answer && answer.server_enabled && answer.settings.enabled;
}

/** Change some of your settings (a section changes only what it names). */
export function useSaveVizSettings() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (changes: VizSettingsChanges) => vizApi.saveSettings(changes),
    onSuccess: (answer, changes) => {
      queryClient.setQueryData(vizKeys.settings, answer);
      if ("enabled" in changes) {
        void queryClient.invalidateQueries({ queryKey: queryKeys.me, exact: true }); // it says whether it's there (menus)
        // Every other answer was a refusal while it was off. Once it's off there is nothing to ask.
        if (answer.settings.enabled) void queryClient.invalidateQueries({ queryKey: vizKeys.all });
      } else if ("disabled_categories" in changes) void queryClient.invalidateQueries({ queryKey: vizKeys.presets });
    },
  });
}

/** What this server offers you (`GET /visualizer/capabilities`). */
export function useVizCapabilities(enabled = true) {
  return useQuery({ queryKey: vizKeys.capabilities, queryFn: vizApi.capabilities, staleTime: 5 * 60_000, retry: retryViz, enabled });
}

/** A list of presets, page by page. */
export function usePresets(query: PresetQuery = {}) {
  return useInfiniteQuery({
    queryKey: vizKeys.presetList(query),
    queryFn: ({ pageParam, signal }) => vizApi.presets({ ...query, cursor: pageParam }, signal),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (page) => page.next_cursor ?? undefined,
    staleTime: 60_000,
    retry: retryViz,
  });
}

export function usePreset(ref: PresetRef | null) {
  return useQuery({ queryKey: vizKeys.preset(ref ?? ""), queryFn: () => vizApi.preset(ref!), staleTime: 60_000, retry: retryViz, enabled: ref !== null });
}

/** The preset in whatever was kept under `vizKeys.presets` (pages of a list, a list, one preset), replaced. */
export function withPreset(data: unknown, preset: Pick<VizPreset, "ref"> & Partial<VizPreset>): unknown {
  if (!data || typeof data !== "object") return data;
  const swap = (p: VizPreset): VizPreset => (p.ref === preset.ref ? { ...p, ...preset } : p);
  if ("pages" in data && Array.isArray(data.pages)) return { ...data, pages: data.pages.map((page) => withPreset(page, preset)) };
  if ("items" in data && Array.isArray(data.items)) return data.items.some((p) => p.ref === preset.ref) ? { ...data, items: data.items.map(swap) } : data;
  return "ref" in data ? swap(data as VizPreset) : data;
}

function show(queryClient: QueryClient, preset: Pick<VizPreset, "ref"> & Partial<VizPreset>) {
  queryClient.setQueriesData({ queryKey: vizKeys.presets }, (data: unknown) => withPreset(data, preset));
}

/** Note something about a preset: a favorite, not in rotations, your own values of its controls. Shown at once. */
export function useMarkPreset() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ preset, changes }: { preset: VizPreset; changes: MarkChanges }) => vizApi.mark(preset.ref, changes),
    onMutate: async ({ preset, changes }) => {
      await queryClient.cancelQueries({ queryKey: vizKeys.presets });
      const { controls, ...marks } = changes;
      show(queryClient, { ref: preset.ref, marks: { ...preset.marks, ...marks, ...(controls === undefined ? {} : { controls: { ...(controls === null ? {} : preset.marks.controls), ...controls } }) } });
    },
    onSuccess: (saved) => show(queryClient, saved),
    onError: (error, { preset }) => {
      show(queryClient, { ref: preset.ref, marks: preset.marks });
      toast.error(errorMessage(error, "Couldn’t save that."));
    },
  });
}
