/**
 * Sonara Quality (Phase 36): live updates from the `quality` channel. Events are snapshots (job progress and state,
 * batched status changes, candidates, the review queue, backups), so the app refreshes the affected queries at most
 * once per `delayMs`, never once per event; after a reconnect everything under `["quality"]` is fetched again.
 * Not desktop-synced; no `next/*` imports.
 */
import type { QueryClient } from "@tanstack/react-query";
import type { RealtimeEvent } from "@/lib/realtime/client";
import { qualityKeys } from "./api";
import type { QualityJob } from "./types";

const FINISHED = new Set(["completed", "failed", "cancelled", "ready", "waiting", "paused"]);

function ids(value: unknown): string[] {
  return Array.isArray(value) ? value.filter((v): v is string => typeof v === "string") : [];
}

/** The query keys an event makes stale. */
export function staleKeys(event: Pick<RealtimeEvent, "type" | "payload">): readonly (readonly unknown[])[] {
  const payload = event.payload ?? {};
  const track = typeof payload.track_id === "string" ? payload.track_id : null;
  switch (event.type) {
    case "quality.job_updated": {
      const keys: (readonly unknown[])[] = [qualityKeys.jobs];
      if (typeof payload.state === "string" && FINISHED.has(payload.state)) {
        keys.push(qualityKeys.overview);
        if (track) keys.push(qualityKeys.track(track));
      }
      return keys;
    }
    case "quality.status_changed":
      return [qualityKeys.overview, ...ids(payload.track_ids).map((id) => qualityKeys.track(id))];
    case "quality.candidates_changed":
      return [qualityKeys.candidates, qualityKeys.overview, ...ids(payload.track_ids).map((id) => qualityKeys.track(id))];
    case "quality.review_changed":
      return [qualityKeys.reviews, qualityKeys.overview];
    case "quality.backup_updated":
      return [qualityKeys.backups, ...(track ? [qualityKeys.track(track)] : [])];
    default:
      return [];
  }
}

/** Apply a progress snapshot to the cached job (no request). */
export function applyProgress(queryClient: QueryClient, event: Pick<RealtimeEvent, "payload">): void {
  const payload = event.payload ?? {};
  const jobId = typeof payload.job_id === "string" ? payload.job_id : null;
  const progress = typeof payload.progress === "number" ? payload.progress : null;
  if (!jobId || progress === null) return;
  queryClient.setQueryData<QualityJob>(qualityKeys.job(jobId), (job) =>
    job ? { ...job, progress, state: typeof payload.state === "string" ? (payload.state as QualityJob["state"]) : job.state, step: typeof payload.step === "string" ? (payload.step as QualityJob["step"]) : job.step } : job,
  );
}

/** A handler for `quality.*` events that batches refreshes (one per `delayMs`). */
export function qualityEventHandler(queryClient: QueryClient, delayMs = 1500): { handle: (event: RealtimeEvent) => void; resync: () => void; stop: () => void } {
  const pending = new Map<string, readonly unknown[]>();
  let timer: ReturnType<typeof setTimeout> | null = null;
  const flush = () => {
    timer = null;
    for (const key of pending.values()) void queryClient.invalidateQueries({ queryKey: [...key] });
    pending.clear();
  };
  return {
    handle(event) {
      if (!event.type.startsWith("quality.")) return;
      if (event.type === "quality.progress") applyProgress(queryClient, event);
      for (const key of staleKeys(event)) pending.set(JSON.stringify(key), key);
      if (pending.size && timer === null) timer = setTimeout(flush, delayMs);
    },
    resync() {
      void queryClient.invalidateQueries({ queryKey: qualityKeys.all });
    },
    stop() {
      if (timer !== null) clearTimeout(timer);
      timer = null;
      pending.clear();
    },
  };
}
