/**
 * Sonara Watch (Phase 37): live updates from the `watch` channel (needs `library.stream`). Events are snapshots
 * (server: `services/watch/events.py`), so the app refreshes the affected queries at most once per `delayMs`, never
 * once per event; after a reconnect everything under `["watch"]` is fetched again. Areas that add query keys put
 * them under the roots in `watchKeys`, so these refreshes reach them without changes here.
 * Not desktop-synced; no `next/*` imports.
 */
import type { QueryClient } from "@tanstack/react-query";
import type { RealtimeEvent } from "@/lib/realtime/client";
import { watchKeys } from "./api";

function ids(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((v): v is string => typeof v === "string") : [];
}

/** The query keys an event makes stale. */
export function staleKeys(event: Pick<RealtimeEvent, "type" | "payload">): readonly (readonly unknown[])[] {
  const payload = event.payload ?? {};
  switch (event.type) {
    case "watch.progress": {
      // Job snapshots: the jobs list always; a finished job may have changed anything the overview counts.
      const keys: (readonly unknown[])[] = [watchKeys.jobs];
      if (typeof payload.state === "string" && ["completed", "failed", "cancelled"].includes(payload.state)) keys.push(watchKeys.overview);
      return keys;
    }
    case "watch.release_changed":
      return [
        watchKeys.releases,
        watchKeys.calendar,
        watchKeys.upcoming,
        watchKeys.overview,
        watchKeys.activity,
        ...ids(payload.release_group_ids).map((id) => watchKeys.release(id)),
      ];
    case "watch.discoveries_changed":
      return [watchKeys.discoveries, watchKeys.overview];
    case "watch.reminder_due":
      return [watchKeys.reminders, watchKeys.upcoming];
    case "watch.monitoring_changed":
      return [watchKeys.artists, watchKeys.targets, watchKeys.overview, watchKeys.activity];
    case "watch.radar_updated":
      return [watchKeys.radar, watchKeys.playlists];
    default:
      return [];
  }
}

/** A handler for `watch.*` events that batches refreshes (one per `delayMs`). */
export function watchEventHandler(queryClient: QueryClient, delayMs = 1500): { handle: (event: RealtimeEvent) => void; resync: () => void; stop: () => void } {
  const pending = new Map<string, readonly unknown[]>();
  let timer: ReturnType<typeof setTimeout> | null = null;
  const flush = () => {
    timer = null;
    for (const key of pending.values()) void queryClient.invalidateQueries({ queryKey: [...key] });
    pending.clear();
  };
  return {
    handle(event) {
      if (!event.type.startsWith("watch.")) return;
      for (const key of staleKeys(event)) pending.set(JSON.stringify(key), key);
      if (pending.size && timer === null) timer = setTimeout(flush, delayMs);
    },
    resync() {
      void queryClient.invalidateQueries({ queryKey: watchKeys.all });
    },
    stop() {
      if (timer !== null) clearTimeout(timer);
      timer = null;
      pending.clear();
    },
  };
}
