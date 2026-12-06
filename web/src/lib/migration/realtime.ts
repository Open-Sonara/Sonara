/**
 * Sonara Migration (Phase 38): live updates from the `migration` channel (signed-in sessions with `migration.use`;
 * never API keys). Events are snapshots (server `services/migrate/events.py`; `migration.progress` is throttled
 * there), so the app refreshes the affected queries at most once per `delayMs`, never once per event; after a
 * reconnect everything under `["migration"]` is fetched again. Areas that add query keys put them under the roots in
 * `migrationKeys`, so these refreshes reach them without changes here.
 * Not desktop-synced; no `next/*` imports.
 */
import type { QueryClient } from "@tanstack/react-query";
import type { RealtimeEvent } from "@/lib/realtime/client";
import { migrationKeys } from "./api";

const FINISHED = new Set(["completed", "completed_with_errors", "failed", "cancelled", "rolled_back", "ready", "paused", "waiting"]);

function id(value: unknown): string | null {
  return typeof value === "string" && value ? value : null;
}

/** The query keys an event makes stale. */
export function staleKeys(event: Pick<RealtimeEvent, "type" | "payload">): readonly (readonly unknown[])[] {
  const payload = event.payload ?? {};
  const job = id(payload.job_id);
  switch (event.type) {
    case "migration.progress":
      // counters only: the job itself; a settled job may change the overview's counts too
      return [...(job ? [migrationKeys.job(job)] : []), ...(typeof payload.state === "string" && FINISHED.has(payload.state) ? [migrationKeys.jobs, migrationKeys.overview] : [])];
    case "migration.job_updated": {
      const keys: (readonly unknown[])[] = [migrationKeys.jobs, migrationKeys.overview];
      if (job) keys.push(migrationKeys.job(job));
      if (job && payload.state === "ready") keys.push(migrationKeys.preview(job));
      return keys;
    }
    case "migration.stage_updated":
      return job ? [migrationKeys.job(job)] : [migrationKeys.jobs];
    case "migration.review_changed":
      return [migrationKeys.reviews, migrationKeys.overview, ...(job ? [migrationKeys.job(job)] : [])];
    case "migration.upload_ready":
      return [migrationKeys.uploads];
    case "migration.source_updated": {
      const source = id(payload.source_id);
      return [migrationKeys.sources, ...(source ? [migrationKeys.source(source)] : [])];
    }
    default:
      return [];
  }
}

/** A handler for `migration.*` events that batches refreshes (one per `delayMs`). */
export function migrationEventHandler(queryClient: QueryClient, delayMs = 1000): { handle: (event: RealtimeEvent) => void; resync: () => void; stop: () => void } {
  const pending = new Map<string, readonly unknown[]>();
  let timer: ReturnType<typeof setTimeout> | null = null;
  const flush = () => {
    timer = null;
    for (const key of pending.values()) void queryClient.invalidateQueries({ queryKey: [...key] });
    pending.clear();
  };
  return {
    handle(event) {
      if (!event.type.startsWith("migration.")) return;
      for (const key of staleKeys(event)) pending.set(JSON.stringify(key), key);
      if (pending.size && timer === null) timer = setTimeout(flush, delayMs);
    },
    resync() {
      void queryClient.invalidateQueries({ queryKey: migrationKeys.all });
    },
    stop() {
      if (timer !== null) clearTimeout(timer);
      timer = null;
      pending.clear();
    },
  };
}
