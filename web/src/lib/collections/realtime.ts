/**
 * Sonara Collections (Phase 35): live updates from the `collection` channel. Events are snapshots (scan and
 * acquisition progress, completeness changes, review and monitoring changes), so the app refreshes the affected
 * queries at most once per `delayMs`, never once per event; after a reconnect everything is fetched again.
 * Not desktop-synced; no `next/*` imports.
 */
import type { QueryClient } from "@tanstack/react-query";
import type { RealtimeEvent } from "@/lib/realtime/client";
import { collectionKeys } from "./api";
import type { CollectionJob } from "./types";

/** The query keys an event makes stale. */
export function staleKeys(event: Pick<RealtimeEvent, "type" | "payload">): readonly (readonly unknown[])[] {
  const payload = event.payload ?? {};
  const id = typeof payload.collection_id === "string" ? payload.collection_id : null;
  switch (event.type) {
    case "collection.progress":
      return payload.final && id ? [collectionKeys.jobs(id), collectionKeys.detail(id), ["collections", "overview"]] : [];
    case "collection.updated":
      if (payload.change === "deleted") return [collectionKeys.lists, ["collections", "overview"]];
      return id ? [collectionKeys.detail(id), collectionKeys.lists, ["collections", "overview"], ["collections", "matrix", id], ["collections", "history", id], ["collections", "listen", id]] : [collectionKeys.all];
    case "collection.review_changed":
    case "collection.monitoring_changed":
      return [["collections", "overview"], ...(id ? [collectionKeys.detail(id)] : [])];
    default:
      return [];
  }
}

/** Apply a progress snapshot to the cached job list of its collection (no request). */
export function applyProgress(queryClient: QueryClient, event: Pick<RealtimeEvent, "payload">): void {
  const payload = event.payload ?? {};
  const id = typeof payload.collection_id === "string" ? payload.collection_id : null;
  const jobId = typeof payload.job_id === "string" ? payload.job_id : null;
  const progress = typeof payload.progress === "number" ? payload.progress : null;
  if (!id || !jobId || progress === null) return;
  queryClient.setQueryData<{ items: CollectionJob[] }>(collectionKeys.jobs(id), (data) =>
    data ? { items: data.items.map((j) => (j.id === jobId ? { ...j, progress, state: j.state === "queued" ? "running" : j.state } : j)) } : data,
  );
}

/** A handler for `collection.*` events that batches refreshes (one per `delayMs`). */
export function collectionEventHandler(queryClient: QueryClient, delayMs = 1500): { handle: (event: RealtimeEvent) => void; resync: () => void; stop: () => void } {
  const pending = new Map<string, readonly unknown[]>();
  let timer: ReturnType<typeof setTimeout> | null = null;
  const flush = () => {
    timer = null;
    for (const key of pending.values()) void queryClient.invalidateQueries({ queryKey: [...key] });
    pending.clear();
  };
  return {
    handle(event) {
      if (!event.type.startsWith("collection.")) return;
      if (event.type === "collection.progress") applyProgress(queryClient, event);
      for (const key of staleKeys(event)) pending.set(JSON.stringify(key), key);
      if (pending.size && timer === null) timer = setTimeout(flush, delayMs);
    },
    resync() {
      void queryClient.invalidateQueries({ queryKey: collectionKeys.all });
    },
    stop() {
      if (timer !== null) clearTimeout(timer);
      timer = null;
      pending.clear();
    },
  };
}
