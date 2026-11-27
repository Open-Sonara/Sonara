"use client";

import { useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query";
import { useCallback } from "react";
import { toast } from "sonner";
import { playlistsApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { AddTracksRequest, Playlist } from "@/lib/api/types";
import { useAuth } from "@/lib/auth/auth-provider";
import { hasPermission } from "@/lib/auth/permissions";

export function usePlaylistsIndex() {
  const { user } = useAuth();
  return useQuery({
    queryKey: queryKeys.playlists,
    queryFn: playlistsApi.list,
    enabled: Boolean(user) && hasPermission(user, "library.stream"),
    staleTime: 30_000,
  });
}

export function useCanCreatePlaylists(): boolean {
  const { user } = useAuth();
  return hasPermission(user, "playlists.create");
}

/** Refreshes everything that shows a playlist after it changed. */
export function invalidatePlaylist(queryClient: QueryClient, id?: string) {
  void queryClient.invalidateQueries({ queryKey: queryKeys.playlists });
  if (id) {
    void queryClient.invalidateQueries({ queryKey: queryKeys.playlist(id) });
    void queryClient.invalidateQueries({ queryKey: queryKeys.playlistEntriesAll(id) });
  }
}

export type AddPayload = Pick<AddTracksRequest, "track_ids" | "album_id" | "artist_id" | "playlist_id">;

/**
 * Adds tracks to a playlist, skipping ones already in it. When everything
 * was a duplicate, the toast offers to add them anyway.
 */
export function useAddToPlaylist() {
  const queryClient = useQueryClient();
  return useCallback(
    async (playlist: Pick<Playlist, "id" | "name">, payload: AddPayload) => {
      const run = async (skipDuplicates: boolean) => {
        const result = await playlistsApi.addTracks(playlist.id, { ...payload, skip_duplicates: skipDuplicates });
        invalidatePlaylist(queryClient, playlist.id);
        return result;
      };
      try {
        const result = await run(true);
        if (result.added === 0 && result.skipped_duplicates > 0) {
          toast.info(
            result.skipped_duplicates === 1 ? `Already in “${playlist.name}”` : `All ${result.skipped_duplicates} are already in “${playlist.name}”`,
            {
              action: {
                label: "Add anyway",
                onClick: () => {
                  run(false)
                    .then((again) => toast.success(`Added ${again.added} to “${playlist.name}”`))
                    .catch((error) => toast.error(errorMessage(error, "Couldn’t add to the playlist.")));
                },
              },
            },
          );
        } else if (result.skipped_duplicates > 0) {
          toast.success(`Added ${result.added} to “${playlist.name}” · ${result.skipped_duplicates} already there were skipped`);
        } else {
          toast.success(result.added === 1 ? `Added to “${playlist.name}”` : `Added ${result.added} tracks to “${playlist.name}”`);
        }
      } catch (error) {
        toast.error(errorMessage(error, "Couldn’t add to the playlist."));
      }
    },
    [queryClient],
  );
}
