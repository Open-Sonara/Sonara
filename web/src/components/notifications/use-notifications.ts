"use client";

import { useInfiniteQuery, useQuery, useQueryClient, type InfiniteData, type QueryClient } from "@tanstack/react-query";
import { useCallback } from "react";
import { toast } from "sonner";
import { notificationsApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { queryKeys } from "@/lib/api/query-keys";
import type { AppNotification, NotificationsPage } from "@/lib/api/types";
import { useAuth } from "@/lib/auth/auth-provider";
import { withNotification, withRead, without } from "@/lib/notifications/notifications";
import { useConnectStore } from "@/stores/connect-store";

type Pages = InfiniteData<NotificationsPage, string | null>;

/**
 * The unread count for the bell. Live updates come over Sonara Connect (in every tab); without a live
 * connection it refreshes when the window regains focus and every few minutes.
 */
export function useUnreadCount() {
  const { user } = useAuth();
  const live = useConnectStore((s) => s.status === "connected");
  return useQuery({
    queryKey: queryKeys.notificationsUnread,
    queryFn: notificationsApi.unreadCount,
    enabled: Boolean(user),
    select: (d) => d.unread_count,
    staleTime: 30_000,
    refetchOnWindowFocus: true,
    refetchInterval: live ? false : 5 * 60_000,
  });
}

export function useNotificationList(unreadOnly: boolean) {
  return useInfiniteQuery({
    queryKey: queryKeys.notifications(unreadOnly),
    queryFn: ({ pageParam }) => notificationsApi.list({ unread: unreadOnly, cursor: pageParam }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next_cursor,
    staleTime: 0,
  });
}

function setUnread(queryClient: QueryClient, unread: number) {
  queryClient.setQueryData(queryKeys.notificationsUnread, { unread_count: unread });
}

function updateLists(queryClient: QueryClient, fn: (data: Pages | undefined, unreadOnly: boolean) => Pages | undefined) {
  for (const unreadOnly of [false, true]) {
    queryClient.setQueryData<Pages>(queryKeys.notifications(unreadOnly), (old) => fn(old, unreadOnly));
  }
}

/** A notification pushed over Sonara Connect: update the bell and the lists without refetching. */
export function applyLiveNotification(queryClient: QueryClient, notification: AppNotification, unread: number) {
  setUnread(queryClient, unread);
  updateLists(queryClient, (old, unreadOnly) => withNotification(old, notification, unread, unreadOnly));
  // A download, scan, import, sync or automation finished: the activity button is out of date.
  if (["downloads", "library", "imports", "subscriptions", "flow", "system"].includes(notification.category)) {
    void queryClient.invalidateQueries({ queryKey: queryKeys.activity });
  }
  // Shared with you, or a collaborator changed your playlist: the playlist lists and page are out of date.
  if (notification.category === "playlists") {
    void queryClient.invalidateQueries({ queryKey: queryKeys.playlists });
    const id = notification.data?.playlist_id;
    if (typeof id === "string") {
      void queryClient.invalidateQueries({ queryKey: queryKeys.playlist(id) });
      void queryClient.invalidateQueries({ queryKey: queryKeys.playlistEntriesAll(id) });
      void queryClient.invalidateQueries({ queryKey: queryKeys.playlistActivity(id) });
    }
  }
}

/** Mark read/unread, mark all read, delete and clear read, with the caches kept in step. */
export function useNotificationActions() {
  const queryClient = useQueryClient();
  const run = useCallback(
    async <T>(task: () => Promise<T>, fallback: string): Promise<T | undefined> => {
      try {
        return await task();
      } catch (error) {
        toast.error(errorMessage(error, fallback));
        void queryClient.invalidateQueries({ queryKey: queryKeys.notificationsAll });
        return undefined;
      }
    },
    [queryClient],
  );
  const mark = useCallback(
    async (ids: string[] | "all", read: boolean) => {
      const result = await run(() => notificationsApi.mark(ids === "all" ? { all: true, read } : { ids, read }), "Couldn’t update the notification.");
      if (!result) return;
      setUnread(queryClient, result.unread_count);
      updateLists(queryClient, (old, unreadOnly) => withRead(old, ids, read, result.unread_count, unreadOnly));
    },
    [queryClient, run],
  );
  const remove = useCallback(
    async (id: string) => {
      const ok = await run(() => notificationsApi.remove(id).then(() => true), "Couldn’t delete the notification.");
      if (!ok) return;
      void queryClient.invalidateQueries({ queryKey: queryKeys.notificationsUnread });
      const unread = queryClient.getQueryData<{ unread_count: number }>(queryKeys.notificationsUnread)?.unread_count ?? 0;
      updateLists(queryClient, (old) => without(old, (n) => n.id !== id, unread));
    },
    [queryClient, run],
  );
  const clearRead = useCallback(async () => {
    const result = await run(() => notificationsApi.clear(true), "Couldn’t clear read notifications.");
    if (!result) return;
    setUnread(queryClient, result.unread_count);
    updateLists(queryClient, (old) => without(old, (n) => !n.read, result.unread_count));
    toast.success("Read notifications cleared");
  }, [queryClient, run]);
  return { mark, remove, clearRead };
}
