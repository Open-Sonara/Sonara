"use client";

import { useEffect } from "react";
import { refreshQueuedTrack, refreshQueuedTracks } from "@/lib/player/queue-refresh";
import { selectCurrentEntry, usePlayerStore } from "@/stores/player-store";

/**
 * Keeps the queue's copies of tracks current: all of them when Sonara opens, and each track again as it starts. Without
 * this a queue saved days ago kept old titles, artists and covers (and remotes showed them for what another device
 * plays).
 */
export function QueueFreshness() {
  useEffect(() => {
    void refreshQueuedTracks();
    let last = selectCurrentEntry(usePlayerStore.getState())?.track.id ?? null;
    return usePlayerStore.subscribe((s) => {
      const id = selectCurrentEntry(s)?.track.id ?? null;
      if (id === last) return;
      last = id;
      if (id) void refreshQueuedTrack(id);
    });
  }, []);
  return null;
}
