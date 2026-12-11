/**
 * Sonara Vault (Phase 40): live updates from the `vault` channel (signed-in sessions with `vault.use`; never API
 * keys). Events are snapshots (server `services/vault/events.py`; `vault.job` progress is throttled to one every
 * 2 s per job there), so the app refreshes the affected queries at most once per `delayMs`, never once per event;
 * after a reconnect everything under `["vault"]` is fetched again. Pages put their query keys under the roots in
 * `vaultKeys`, so these refreshes reach them without changes here.
 * Not desktop-synced; no `next/*` imports.
 */
import type { QueryClient } from "@tanstack/react-query";
import type { RealtimeEvent } from "@/lib/realtime/client";

/** Query key roots of the Vault pages (each area adds its keys under one of these). */
export const vaultKeys = {
  all: ["vault"] as const,
  overview: ["vault", "overview"] as const,
  health: ["vault", "health"] as const,
  alerts: ["vault", "alerts"] as const,
  jobs: ["vault", "jobs"] as const,
  job: (id: string) => ["vault", "jobs", id] as const,
  points: ["vault", "points"] as const,
  point: (id: string) => ["vault", "points", id] as const,
  restores: ["vault", "restores"] as const,
  restore: (id: string) => ["vault", "restores", id] as const,
  bin: ["vault", "recycle-bin"] as const,
};

const SETTLED = new Set(["completed", "failed", "cancelled", "paused", "waiting"]);

function id(value: unknown): string | null {
  return typeof value === "string" && value ? value : null;
}

/** The query keys an event makes stale. */
export function staleKeys(event: Pick<RealtimeEvent, "type" | "payload">): readonly (readonly unknown[])[] {
  const payload = event.payload ?? {};
  switch (event.type) {
    case "vault.job": {
      const job = id(payload.job_id);
      const keys: (readonly unknown[])[] = job ? [vaultKeys.job(job)] : [vaultKeys.jobs];
      if (typeof payload.status === "string" && (SETTLED.has(payload.status) || payload.status === "queued")) {
        keys.push(vaultKeys.jobs, vaultKeys.overview);
        const point = id(payload.point_id);
        if (point) keys.push(vaultKeys.point(point), vaultKeys.points);
        const restore = id(payload.restore_id);
        if (restore) keys.push(vaultKeys.restore(restore), vaultKeys.restores);
      }
      return keys;
    }
    case "vault.point": {
      const point = id(payload.point_id);
      return [vaultKeys.points, vaultKeys.overview, ...(point ? [vaultKeys.point(point)] : [])];
    }
    case "vault.alert":
      return [vaultKeys.alerts, vaultKeys.health, vaultKeys.overview];
    case "vault.restore": {
      const restore = id(payload.restore_id);
      return [vaultKeys.restores, ...(restore ? [vaultKeys.restore(restore)] : [])];
    }
    case "vault.bin":
      return [vaultKeys.bin];
    default:
      return [];
  }
}

/** A handler for `vault.*` events that batches refreshes (one per `delayMs`). */
export function vaultEventHandler(queryClient: QueryClient, delayMs = 1000): { handle: (event: RealtimeEvent) => void; resync: () => void; stop: () => void } {
  const pending = new Map<string, readonly unknown[]>();
  let timer: ReturnType<typeof setTimeout> | null = null;
  const flush = () => {
    timer = null;
    for (const key of pending.values()) void queryClient.invalidateQueries({ queryKey: [...key] });
    pending.clear();
  };
  return {
    handle(event) {
      if (!event.type.startsWith("vault.")) return;
      for (const key of staleKeys(event)) pending.set(JSON.stringify(key), key);
      if (pending.size && timer === null) timer = setTimeout(flush, delayMs);
    },
    resync() {
      void queryClient.invalidateQueries({ queryKey: vaultKeys.all });
    },
    stop() {
      if (timer !== null) clearTimeout(timer);
      timer = null;
      pending.clear();
    },
  };
}
