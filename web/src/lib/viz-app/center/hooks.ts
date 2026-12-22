"use client";

/**
 * Sonara Visualizer (Phase 44), U2: what the presets gallery asks for and changes. Answers go under `vizKeys.presets`, so a
 * change on another device (`visualizer.settings.updated`) and the marks the foundation's `useMarkPreset` shows at once
 * reach them too.
 * Not desktop-synced; no `next/*` imports.
 */
import { type QueryClient, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useSyncExternalStore } from "react";
import { toast } from "sonner";
import { errorMessage } from "@/lib/api/errors";
import { recycleApi } from "@/lib/vault/recycle";
import { workspaceApi } from "@/lib/api/endpoints";
import { retryViz, vizApi } from "../api";
import { vizKeys } from "../keys";
import { readPresetRef } from "../nav";
import type { PresetRef, VizPreset } from "../types";
import { centerApi, centerKeys } from "./api";
import { canStartCollections, canStartModules, canStartPresets, onStarterChange } from "./start";
import type { GalleryPreset, PresetDetail } from "./types";

/** Every preset this person can see (built-in, own, shared here, from modules), refreshed by live updates. */
export function useGallery(enabled = true) {
  return useQuery({ queryKey: centerKeys.allPresets, queryFn: ({ signal }) => centerApi.allPresets(signal), staleTime: 60_000, retry: retryViz, enabled });
}

/** Whether the player's view can start a preset now. */
export function useCanStart(): boolean {
  return useSyncExternalStore(onStarterChange, canStartPresets, () => false);
}

/** Whether the player's view can show a module's visualizer now. */
export function useCanStartModules(): boolean {
  return useSyncExternalStore(onStarterChange, canStartModules, () => false);
}

/** Whether the player's view can play a collection now. */
export function useCanStartCollections(): boolean {
  return useSyncExternalStore(onStarterChange, canStartCollections, () => false);
}

/** One preset with its document (cached under `vizKeys.preset`). */
export function fetchPreset(queryClient: QueryClient, ref: PresetRef): Promise<PresetDetail> {
  return queryClient.fetchQuery({ queryKey: vizKeys.preset(ref), queryFn: () => centerApi.preset(ref), staleTime: 60_000 });
}

/** A preset's document for a preview: built-in ones come with the app (also offline), the rest from the server. */
export async function presetDocument(queryClient: QueryClient, ref: PresetRef): Promise<unknown> {
  if (ref.startsWith("builtin:")) {
    const { loadBuiltin } = await import("@/lib/visualizer/presets/index");
    const doc = await loadBuiltin(ref.slice("builtin:".length));
    if (doc) return doc;
  }
  return (await fetchPreset(queryClient, ref)).document;
}

export function usePresetDetail(ref: PresetRef | null) {
  return useQuery({ queryKey: vizKeys.preset(ref ?? ""), queryFn: () => centerApi.preset(ref!), staleTime: 60_000, retry: retryViz, enabled: ref !== null });
}

function refresh(queryClient: QueryClient) {
  return queryClient.invalidateQueries({ queryKey: vizKeys.presets });
}

/** A copy of any preset one can see; it's the person's own and private. */
export function useCopyPreset() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ preset, name }: { preset: Pick<VizPreset, "ref" | "name">; name?: string }) => centerApi.copy(preset.ref, name),
    onSuccess: async (saved) => {
      await refresh(queryClient);
      toast.success(`Made “${saved.preset.name}”. It’s yours to change.`);
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t make a copy.")),
  });
}

/** Share one's own preset with everyone on this server, or take it back. */
export function useSharePreset() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ preset, share }: { preset: Pick<VizPreset, "ref" | "version" | "name">; share: boolean }) => centerApi.share(preset, share ? "server" : "private"),
    onSuccess: async (saved, { share }) => {
      await refresh(queryClient);
      toast.success(share ? `Everyone on this server can use “${saved.preset.name}” now.` : `Only you see “${saved.preset.name}” now.`);
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t change who sees it.")),
  });
}

/** The preset the Visualizer starts with (`settings.start_preset`); null: the one used last. */
export function useStartPreset() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (ref: PresetRef | null) => vizApi.saveSettings({ start_preset: ref }),
    onSuccess: (answer, ref) => {
      queryClient.setQueryData(vizKeys.settings, answer);
      void queryClient.invalidateQueries({ queryKey: vizKeys.picks });
      toast.success(ref ? "The visualizer starts with this preset now." : "The visualizer starts with the preset you used last.");
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t save that.")),
  });
}

/** The recycle bin entry of a preset that was just deleted (the newest of its id). */
async function binEntry(ref: PresetRef): Promise<string | null> {
  const id = readPresetRef(ref)?.slice("preset:".length);
  if (!id) return null;
  const page = await recycleApi.list({ entity_type: "visualizer_preset", state: "trashed", limit: 50 });
  return page.items.find((entry) => entry.entity_id === id)?.id ?? null;
}

/** Deletes one's own preset into the recycle bin, with "Undo" in the message for a while. */
export function useDeletePreset() {
  const queryClient = useQueryClient();
  const undo = useMutation({
    mutationFn: async (ref: PresetRef) => {
      const entry = await binEntry(ref);
      if (!entry) throw new Error("It isn’t in the recycle bin any more.");
      await recycleApi.restore(entry);
    },
    onSuccess: async () => {
      await refresh(queryClient);
      toast.success("The preset is back.");
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t bring it back. Look for it in Vault → Recycle bin.")),
  });
  return useMutation({
    mutationFn: (preset: Pick<GalleryPreset, "ref" | "name">) => centerApi.remove(preset.ref),
    onMutate: (preset) => {
      // Gone from the lists at once; the answer brings it back if the server says no.
      queryClient.setQueryData<{ items: GalleryPreset[] }>(centerKeys.allPresets, (data) => (data ? { items: data.items.filter((p) => p.ref !== preset.ref) } : data));
    },
    onSuccess: (_, preset) => {
      void refresh(queryClient);
      toast(`Moved “${preset.name}” to the recycle bin.`, { action: { label: "Undo", onClick: () => undo.mutate(preset.ref) }, duration: 10_000 });
    },
    onError: (error) => {
      void refresh(queryClient);
      toast.error(errorMessage(error, "Couldn’t delete it."));
    },
  });
}

/** Adds a preset to Your Library and pins it to the sidebar (`visualizer:<ref>`), or unpins it. */
export function usePinPreset() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async ({ preset, pin }: { preset: Pick<VizPreset, "ref" | "name">; pin: boolean }) => {
      const key = `visualizer:${preset.ref}`;
      if (!pin) return workspaceApi.unpin(key);
      await workspaceApi.addItem(key);
      return workspaceApi.pin(key);
    },
    onSuccess: (_, { preset, pin }) => {
      void queryClient.invalidateQueries({ queryKey: ["me", "library"] });
      toast.success(pin ? `Pinned “${preset.name}” to the sidebar.` : `Unpinned “${preset.name}” from the sidebar.`);
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t change the sidebar.")),
  });
}

/** What an update of an installed preset would change (nothing is saved), and the update itself. */
export function useUpdatePreset() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ preset, dryRun }: { preset: Pick<GalleryPreset, "ref" | "name">; dryRun: boolean }) => centerApi.update(preset.ref, { dry_run: dryRun }),
    onSuccess: async (answer, { preset }) => {
      if (answer.dry_run) return;
      queryClient.setQueryData(vizKeys.preset(preset.ref), answer.preset);
      await refresh(queryClient);
      toast.success(`“${preset.name}” is at version ${answer.version} now.`);
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t update it.")),
  });
}

/** Puts an installed preset back as it came (the person's changes go), or one changed part of it. */
export function useResetPreset() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ preset, paths }: { preset: Pick<GalleryPreset, "ref" | "version" | "name">; paths?: string[] }) => centerApi.reset(preset, paths),
    onSuccess: async (answer, { preset }) => {
      queryClient.setQueryData(vizKeys.preset(preset.ref), answer.preset);
      await refresh(queryClient);
      toast.success(`“${preset.name}” is as it came again.`);
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t put it back.")),
  });
}
