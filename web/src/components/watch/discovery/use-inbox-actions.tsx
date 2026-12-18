"use client";

/**
 * Sonara Watch (Phase 37), WD: carrying out Discovery Inbox actions on one item or many (shared by the inbox page and
 * the artist page's Discoveries), with the snooze dialog and what to refresh afterwards.
 */
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { toast } from "sonner";
import { tracksApi } from "@/lib/api/endpoints";
import { errorMessage } from "@/lib/api/errors";
import { playTracks } from "@/lib/library/play";
import { usePlaylistsIndex } from "@/lib/library/use-playlists";
import { addablePlaylists } from "@/lib/playlists/sharing";
import { watchKeys } from "@/lib/watch/api";
import { INBOX_ACTION_LABELS, inboxApi, runInboxAction, type InboxBulkResult } from "@/lib/watch/discovery";
import type { InboxAction, InboxItem } from "@/lib/watch/types";
import type { InboxItemHandlers } from "./inbox-item";
import { SnoozeDialog } from "./snooze-dialog";

const DONE_MESSAGES: Partial<Record<InboxAction, string>> = {
  dismiss: "Dismissed",
  snooze: "Snoozed",
  ignore: "Ignored: it won’t come back",
  done: "Marked as done",
  restore: "Back in your inbox",
  wishlist: "Added to your Wishlist",
  acquire: "Requested",
  approve: "Approved",
  monitor_artist: "Monitoring the artist",
  monitor_release: "Monitoring the release",
  monitor_composition: "Monitoring the song",
  remind: "You’ll get a reminder",
  add_to_playlist: "Added to the playlist",
};

/** "Done for 3 items; 1 failed: That item isn't in your Discovery Inbox." */
export function bulkMessage(action: InboxAction, result: InboxBulkResult): { ok: string | null; failed: string | null } {
  const label = DONE_MESSAGES[action] ?? "Done";
  const ok = result.done.length ? `${label}: ${result.done.length} ${result.done.length === 1 ? "item" : "items"}` : null;
  const first = result.failed[0];
  const failed = first ? `${result.failed.length} ${result.failed.length === 1 ? "item" : "items"} couldn’t be changed: ${first.message}` : null;
  return { ok, failed };
}

export function useInboxActions({ onBulkDone }: { onBulkDone?: () => void } = {}) {
  const queryClient = useQueryClient();
  const playlistsQuery = usePlaylistsIndex();
  const [snoozing, setSnoozing] = useState<string[] | null>(null);
  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: watchKeys.discoveries });
    void queryClient.invalidateQueries({ queryKey: watchKeys.overview });
  };
  const one = useMutation({
    mutationFn: ({ key, action, params, until }: { key: string; action: InboxAction; params?: Record<string, unknown>; until?: string }) => runInboxAction(key, action, params, until),
    onSuccess: (_, v) => {
      toast.success(DONE_MESSAGES[v.action] ?? "Done");
      setSnoozing(null);
      refresh();
    },
    onError: (e, v) => toast.error(errorMessage(e, `Couldn’t ${INBOX_ACTION_LABELS[v.action].toLowerCase()}.`)),
  });
  const many = useMutation({
    mutationFn: ({ keys, action, until }: { keys: string[]; action: InboxAction; until?: string }) => inboxApi.bulk(keys, action, {}, until),
    onSuccess: (result, v) => {
      const { ok, failed } = bulkMessage(v.action, result);
      if (ok) toast.success(ok);
      if (failed) toast.error(failed);
      setSnoozing(null);
      refresh();
      onBulkDone?.();
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t change those items.")),
  });
  const play = useMutation({
    mutationFn: async (item: InboxItem) => {
      if (!item.track_id) throw new Error("Nothing to play.");
      playTracks([await tracksApi.get(item.track_id)], 0, { source: { kind: "watch" } });
    },
    onError: (e) => toast.error(errorMessage(e, "Couldn’t play that.")),
  });
  const handlers: InboxItemHandlers = {
    onAction: (item, action, params) => one.mutate({ key: item.item_key, action, params }),
    onSnooze: (item) => setSnoozing([item.item_key]),
    onPlay: (item) => play.mutate(item),
  };
  const busy = one.isPending || many.isPending;
  const snoozeDialog = (
    <SnoozeDialog
      open={snoozing !== null}
      count={snoozing?.length ?? 0}
      busy={busy}
      onOpenChange={(open) => !open && setSnoozing(null)}
      onSnooze={(until) => {
        if (!snoozing) return;
        if (snoozing.length === 1) one.mutate({ key: snoozing[0], action: "snooze", until });
        else many.mutate({ keys: snoozing, action: "snooze", until });
      }}
    />
  );
  return {
    handlers,
    busy,
    playlists: addablePlaylists(playlistsQuery.data?.playlists ?? []),
    bulk: (keys: string[], action: InboxAction) => (action === "snooze" ? setSnoozing(keys) : many.mutate({ keys, action })),
    snoozeDialog,
  };
}
