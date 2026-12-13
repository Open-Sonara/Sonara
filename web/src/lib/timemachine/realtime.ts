/**
 * Sonara Time Machine (Phase 41): live updates from the `timemachine` channel (signed-in sessions with
 * `library.stream`, the owner only; never API keys). Events are snapshots (server `services/timemachine/events.py`;
 * `timemachine.job.progress` is throttled to one every 2 s per job there), so the app refreshes the affected queries
 * at most once per `delayMs`, never once per event; after a reconnect everything under `["timemachine"]` is fetched
 * again. Pages put their query keys under the roots in `timeMachineKeys`, so these refreshes reach them without
 * changes here.
 * Not desktop-synced; no `next/*` imports.
 */
import type { QueryClient } from "@tanstack/react-query";
import type { RealtimeEvent } from "@/lib/realtime/client";

/** Query key roots of the Time Machine pages (each area adds its keys under one of these). */
export const timeMachineKeys = {
  all: ["timemachine"] as const,
  preferences: ["timemachine", "preferences"] as const,
  overview: ["timemachine", "overview"] as const,
  coverage: ["timemachine", "coverage"] as const,
  periods: ["timemachine", "periods"] as const,
  statistics: (spec: string) => ["timemachine", "periods", "statistics", spec] as const,
  resolve: (specs: string) => ["timemachine", "periods", "resolve", specs] as const,
  timeline: ["timemachine", "timeline"] as const,
  jobs: ["timemachine", "jobs"] as const,
  job: (id: string) => ["timemachine", "jobs", id] as const,
  /** BM's soundtracks (W1 shows them). */
  mixes: ["timemachine", "mixes"] as const,
  /** BE's listening eras (W3). */
  eras: ["timemachine", "eras"] as const,
  /** BP's memories (W3). */
  memories: ["timemachine", "memories"] as const,
};

const SETTLED = new Set(["completed", "failed", "cancelled"]);

function id(value: unknown): string | null {
  return typeof value === "string" && value ? value : null;
}

/** The query keys an event makes stale. A finished job or new coverage may change any history read. */
export function staleKeys(event: Pick<RealtimeEvent, "type" | "payload">): readonly (readonly unknown[])[] {
  const payload = event.payload ?? {};
  switch (event.type) {
    case "timemachine.job.updated":
    case "timemachine.job.progress": {
      const job = id(payload.job_id);
      const keys: (readonly unknown[])[] = [timeMachineKeys.jobs, timeMachineKeys.overview];
      if (job) keys.push(timeMachineKeys.job(job));
      if (typeof payload.status === "string" && SETTLED.has(payload.status) && payload.kind === "mix") keys.push(timeMachineKeys.mixes);
      return keys;
    }
    case "timemachine.coverage.updated":
      // the rollups changed: every history read may give another answer
      return [timeMachineKeys.all];
    case "timemachine.mix.ready":
      return [timeMachineKeys.mixes, timeMachineKeys.overview];
    case "timemachine.era.detected":
      return [timeMachineKeys.eras, timeMachineKeys.overview];
    case "timemachine.memory.updated":
      return [timeMachineKeys.memories, timeMachineKeys.overview];
    default:
      return [];
  }
}

/** A handler for `timemachine.*` events that batches refreshes (one per `delayMs`). */
export function timeMachineEventHandler(queryClient: QueryClient, delayMs = 1000): { handle: (event: RealtimeEvent) => void; resync: () => void; stop: () => void } {
  const pending = new Map<string, readonly unknown[]>();
  let timer: ReturnType<typeof setTimeout> | null = null;
  const flush = () => {
    timer = null;
    for (const key of pending.values()) void queryClient.invalidateQueries({ queryKey: [...key] });
    pending.clear();
  };
  return {
    handle(event) {
      if (!event.type.startsWith("timemachine.")) return;
      for (const key of staleKeys(event)) pending.set(JSON.stringify(key), key);
      if (pending.size && timer === null) timer = setTimeout(flush, delayMs);
    },
    resync() {
      void queryClient.invalidateQueries({ queryKey: timeMachineKeys.all });
    },
    stop() {
      if (timer !== null) clearTimeout(timer);
      timer = null;
      pending.clear();
    },
  };
}
