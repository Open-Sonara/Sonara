"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback } from "react";
import { toast } from "sonner";
import { favoritesApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { FavoriteType, ItemList } from "@/lib/api/types";
import { useLikesStore } from "@/stores/likes-store";

/** Like/unlike a track with an optimistic update shared across the app. */
export function useToggleTrackLike() {
  const queryClient = useQueryClient();
  return useCallback(
    async (trackId: string, liked: boolean) => {
      const { setTrack } = useLikesStore.getState();
      setTrack(trackId, liked);
      try {
        if (liked) await favoritesApi.like("track", trackId);
        else await favoritesApi.unlike("track", trackId);
        void queryClient.invalidateQueries({ queryKey: queryKeys.likedTracks });
        void queryClient.invalidateQueries({ queryKey: queryKeys.playlists });
      } catch (error) {
        setTrack(trackId, !liked);
        toast.error(errorMessage(error, liked ? "Couldn’t add to Liked Songs." : "Couldn’t remove from Liked Songs."));
      }
    },
    [queryClient],
  );
}

/** Which of `ids` (albums, artists, playlists) the user has liked. */
export function useFavoriteIds(type: Exclude<FavoriteType, "track">, ids: string[]) {
  const key = [...ids].sort().join(",");
  return useQuery({
    queryKey: queryKeys.favoriteIds(type, key),
    queryFn: () => favoritesApi.ids(type, ids),
    enabled: ids.length > 0,
    select: (data) => new Set(data.items),
  });
}

export function useToggleFavorite(type: Exclude<FavoriteType, "track">, ids: string[]) {
  const queryClient = useQueryClient();
  const key = queryKeys.favoriteIds(type, [...ids].sort().join(","));
  return useMutation({
    mutationFn: ({ id, liked }: { id: string; liked: boolean }) =>
      liked ? favoritesApi.like(type, id) : favoritesApi.unlike(type, id),
    onMutate: async ({ id, liked }) => {
      await queryClient.cancelQueries({ queryKey: key });
      const previous = queryClient.getQueryData<ItemList<string>>(key);
      queryClient.setQueryData<ItemList<string>>(key, (old) => {
        const set = new Set(old?.items ?? []);
        if (liked) set.add(id);
        else set.delete(id);
        return { items: [...set] };
      });
      return { previous };
    },
    onError: (error, _vars, context) => {
      queryClient.setQueryData(key, context?.previous);
      toast.error(errorMessage(error, "Couldn’t update your library."));
    },
    onSettled: () => void queryClient.invalidateQueries({ queryKey: ["favorites", "ids", type] }),
  });
}
