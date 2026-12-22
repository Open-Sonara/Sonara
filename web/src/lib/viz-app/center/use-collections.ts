"use client";

/**
 * Sonara Visualizer (Phase 44), U2: what the collections pages ask for and change. Answers go under `vizKeys.collections`,
 * so a change on another device (`visualizer.settings.updated`) reaches them.
 * Not desktop-synced; no `next/*` imports.
 */
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { errorMessage, isApiError } from "@/lib/api/errors";
import type { UUID } from "@/lib/api/types";
import { recycleApi } from "@/lib/vault/recycle";
import { retryViz } from "../api";
import { vizKeys } from "../keys";
import { centerApi, centerKeys } from "./api";
import type { CollectionChanges, CollectionConfig, VizCollection, VizCollectionDetail } from "./types";

export function useCollections() {
  return useInfiniteQuery({
    queryKey: centerKeys.collections,
    queryFn: ({ pageParam }) => centerApi.collections(pageParam ? { cursor: pageParam } : {}),
    initialPageParam: "",
    getNextPageParam: (page) => page.next_cursor ?? undefined,
    staleTime: 30_000,
    retry: retryViz,
  });
}

export function useCollection(id: UUID | null) {
  return useQuery({ queryKey: centerKeys.collection(id ?? ""), queryFn: () => centerApi.collection(id!), enabled: id !== null, staleTime: 30_000, retry: retryViz });
}

function refresh(queryClient: ReturnType<typeof useQueryClient>) {
  return Promise.all([queryClient.invalidateQueries({ queryKey: vizKeys.collections }), queryClient.invalidateQueries({ queryKey: vizKeys.settings })]);
}

/** The sentence for a save that didn't go through. */
export function saveError(error: unknown): string {
  if (isApiError(error) && error.status === 409 && error.details?.reason === "version") return "It was changed somewhere else meanwhile. Reload to see that, then make your change again.";
  return errorMessage(error, "Couldn’t save that.");
}

export function useCreateCollection() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (body: { name: string; description?: string; config?: Partial<CollectionConfig> & { items: CollectionConfig["items"] } }) => centerApi.createCollection(body),
    onSuccess: (saved) => {
      queryClient.setQueryData(centerKeys.collection(saved.id), saved);
      void refresh(queryClient);
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t make the collection.")),
  });
}

/** Saves changes; the answer is the collection as it's kept now. */
export function useSaveCollection() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ id, changes }: { id: UUID; changes: CollectionChanges }) => centerApi.updateCollection(id, changes),
    onSuccess: (saved) => {
      queryClient.setQueryData(centerKeys.collection(saved.id), saved);
      void refresh(queryClient);
    },
    onError: (error) => toast.error(saveError(error)),
  });
}

export function useCopyCollection() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (collection: Pick<VizCollection, "id" | "name">) => centerApi.copyCollection(collection.id),
    onSuccess: (saved) => {
      void refresh(queryClient);
      toast.success(`Made “${saved.name}”. It’s yours to change.`);
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t make a copy.")),
  });
}

/** Deletes one's own collection into the recycle bin (its presets stay), with "Undo" for a while. */
export function useDeleteCollection() {
  const queryClient = useQueryClient();
  const undo = useMutation({
    mutationFn: async (id: UUID) => {
      const page = await recycleApi.list({ entity_type: "visualizer_collection", state: "trashed", limit: 50 });
      const entry = page.items.find((e) => e.entity_id === id);
      if (!entry) throw new Error("It isn’t in the recycle bin any more.");
      await recycleApi.restore(entry.id);
    },
    onSuccess: async () => {
      await refresh(queryClient);
      toast.success("The collection is back.");
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t bring it back. Look for it in Vault → Recycle bin.")),
  });
  return useMutation({
    mutationFn: (collection: Pick<VizCollection, "id" | "name">) => centerApi.deleteCollection(collection.id),
    onSuccess: (_, collection) => {
      queryClient.removeQueries({ queryKey: centerKeys.collection(collection.id) });
      void refresh(queryClient);
      toast(`Moved “${collection.name}” to the recycle bin. Its presets stay.`, { action: { label: "Undo", onClick: () => undo.mutate(collection.id) }, duration: 10_000 });
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t delete it.")),
  });
}

/** What an update of an installed collection brings (`dryRun`), and the update. */
export function useUpdateCollection() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ id, dryRun }: { id: UUID; dryRun: boolean }) => centerApi.updateInstalledCollection(id, { dry_run: dryRun }),
    onSuccess: async (answer) => {
      if (answer.dry_run) return;
      queryClient.setQueryData(centerKeys.collection(answer.collection.id), answer.collection);
      await Promise.all([refresh(queryClient), queryClient.invalidateQueries({ queryKey: vizKeys.presets })]);
      toast.success(`“${answer.collection.name}” is at version ${answer.version} now.`);
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t update it.")),
  });
}

export function useResetCollection() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (collection: Pick<VizCollectionDetail, "id" | "version">) => centerApi.resetCollection(collection),
    onSuccess: async (saved) => {
      queryClient.setQueryData(centerKeys.collection(saved.id), saved);
      await refresh(queryClient);
      toast.success(`“${saved.name}” is as it came again.`);
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t put it back.")),
  });
}
