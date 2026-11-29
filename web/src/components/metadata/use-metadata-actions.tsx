"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useCallback } from "react";
import { toast } from "sonner";
import { metadataApi, tracksApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import type { UndoResult } from "@/lib/api/types";
import { useAuth } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";
import { toPlayerTrack } from "@/lib/library/track-mapping";
import { conflictMessage } from "@/lib/metadata/sources";
import { usePlayerStore } from "@/stores/player-store";

/** Query roots that show catalog metadata somewhere. */
const CATALOG_ROOTS = new Set([
  "tracks", "albums", "artists", "genres", "eras", "search", "metadata", "favorites", "playlists", "history", "moods", "languages", "duplicates",
  "recognition", "tags", "smart", "recommendations", "statistics", "playback", "me",
]); // prettier-ignore

/**
 * The queue keeps its own copies of tracks: read them again (the current one first) so the player, the queue and the
 * side panel show an edit at once. Playback isn't touched. A failure leaves the queue as it was.
 */
export async function refreshQueuedTracks(): Promise<void> {
  const { queue, index } = usePlayerStore.getState();
  const current = queue[index]?.track.id;
  const ids = [...new Set([...(current ? [current] : []), ...queue.map((e) => e.track.id)])].slice(0, 200);
  if (ids.length === 0) return;
  try {
    const { items } = await tracksApi.byIds(ids);
    usePlayerStore.getState().updateTracks(items.map(toPlayerTrack));
  } catch {
    // Kept as it was; the next play reads the track again anyway.
  }
}

/** Refreshes everything that displays titles, artists, albums or genres after an edit, the queue included. */
export function useRefreshCatalog() {
  const queryClient = useQueryClient();
  return useCallback(() => {
    void refreshQueuedTracks();
    return queryClient.invalidateQueries({ predicate: (q) => typeof q.queryKey[0] === "string" && CATALOG_ROOTS.has(q.queryKey[0]) });
  }, [queryClient]);
}

export function useCanEditMetadata(): boolean {
  const { user } = useAuth();
  return hasPermission(user, "metadata.edit");
}

/** Toast for an undo: success, or which fields were left alone because they changed again since. */
export function announceUndo(result: UndoResult) {
  if (result.conflicts.length === 0) {
    toast.success("Change undone");
    return;
  }
  const shown = result.conflicts.slice(0, 3).map(conflictMessage);
  const more = result.conflicts.length - shown.length;
  toast.warning(
    `Undone, except ${result.conflicts.length} field${result.conflicts.length === 1 ? "" : "s"} that changed again since`,
    { description: [...shown, more > 0 ? `and ${more} more` : null].filter(Boolean).join(" · "), duration: 12_000 },
  );
}

/** Undo a change set; refreshes the catalog and reports conflicts. */
export function useUndoChange(onResult?: (id: string, result: UndoResult) => void) {
  const refresh = useRefreshCatalog();
  return useMutation({
    mutationFn: (id: string) => metadataApi.undo(id),
    onSuccess: (result, id) => {
      void refresh();
      announceUndo(result);
      onResult?.(id, result);
    },
    onError: (error) => toast.error(errorMessage(error, "Couldn’t undo that change.")),
  });
}

/** Success toast for an edit, with an Undo action when the server recorded a change set. */
export function useEditToast() {
  const undo = useUndoChange();
  return useCallback(
    (message: string, changeSetId: string | null | undefined) => {
      toast.success(message, changeSetId ? { action: { label: "Undo", onClick: () => undo.mutate(changeSetId) } } : undefined);
    },
    [undo],
  );
}
