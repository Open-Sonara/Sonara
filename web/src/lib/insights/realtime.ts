/**
 * Sonara Insights (Phase 43): live updates from the `insights` channel (signed-in people with `library.stream`; never API
 * keys). Events only say that something changed (ids, states and counts: server `services/insights/signals.py`), so the app
 * fetches the affected queries again, at most once per `delayMs`. After a reconnect everything under `["insights"]` is
 * fetched again. Pages put their query keys under the roots in `./keys.ts`, so these refreshes reach them without changes
 * here.
 * Not desktop-synced; no `next/*` imports.
 */
import type { QueryClient } from "@tanstack/react-query";
import type { RealtimeEvent } from "@/lib/realtime/client";
import { insightsKeys } from "./keys";

type Key = readonly unknown[];

const COUNTED: readonly Key[] = [insightsKeys.numbers, insightsKeys.status];

/** What a finished job may have changed. A counted question (`query`) is fetched by whoever waits for it. */
const JOB_RESULTS: Record<string, readonly Key[]> = {
  report: [insightsKeys.reports],
  export: [insightsKeys.exports],
  recount: COUNTED,
  achievements: [insightsKeys.achievements],
  snapshot: [insightsKeys.library],
  playlist: [["playlists"]],
  cleanup: [...COUNTED, insightsKeys.exports, insightsKeys.reports],
  validate: [insightsKeys.server],
  extension: [insightsKeys.dashboards, insightsKeys.extensions],
};

/** The query keys an event makes stale. */
export function staleKeys(event: Pick<RealtimeEvent, "type" | "payload">): readonly Key[] {
  const payload = event.payload ?? {};
  switch (event.type) {
    case "insights.updated":
    case "insights.aggregation_completed":
      return COUNTED;
    case "insights.milestone_reached":
      return [insightsKeys.achievements];
    case "insights.dashboard_updated":
      return [insightsKeys.dashboards];
    case "insights.report_started":
    case "insights.report_completed":
    case "insights.report_failed":
      return [insightsKeys.reports];
    case "insights.export_completed":
      return [insightsKeys.exports];
    case "insights.threshold_reached":
      return [insightsKeys.server];
    case "insights.job_updated": {
      const done = payload.status === "completed" && typeof payload.kind === "string" ? JOB_RESULTS[payload.kind] : undefined;
      return done ? [insightsKeys.jobs, ...done] : [insightsKeys.jobs];
    }
    default:
      return [];
  }
}

/** A handler for `insights.*` events that batches refreshes (one per `delayMs`). */
export function insightsEventHandler(queryClient: QueryClient, delayMs = 1000): { handle: (event: RealtimeEvent) => void; resync: () => void; stop: () => void } {
  const pending = new Map<string, Key>();
  let timer: ReturnType<typeof setTimeout> | null = null;
  const flush = () => {
    timer = null;
    for (const key of pending.values()) void queryClient.invalidateQueries({ queryKey: [...key] });
    pending.clear();
  };
  return {
    handle(event) {
      if (!event.type.startsWith("insights.")) return;
      for (const key of staleKeys(event)) pending.set(JSON.stringify(key), key);
      if (pending.size && timer === null) timer = setTimeout(flush, delayMs);
    },
    resync() {
      void queryClient.invalidateQueries({ queryKey: insightsKeys.all });
    },
    stop() {
      if (timer !== null) clearTimeout(timer);
      timer = null;
      pending.clear();
    },
  };
}
