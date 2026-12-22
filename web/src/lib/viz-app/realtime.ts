/**
 * Sonara Visualizer (Phase 44): live updates from the `visualizer` channel (signed-in people with `library.stream`, about
 * themselves). Events only say that something changed (ids, references, codes and counts: server
 * `services/visualizer/events.py`), so the app fetches the affected queries again, at most once per `delayMs`. After a
 * reconnect everything under `["visualizer"]` is fetched again. Pages put their query keys under the roots in `./keys.ts`,
 * so these refreshes reach them without changes here. What moves with the music goes over `/ws/visualizer`, not this way.
 * Not desktop-synced; no `next/*` imports.
 */
import type { QueryClient } from "@tanstack/react-query";
import { queryKeys } from "@/lib/api/query-keys";
import type { RealtimeEvent } from "@/lib/realtime/client";
import { vizKeys } from "./keys";
import { heardLive } from "./live/doorbell";
import { heardVizEvent } from "./player";

type Key = readonly unknown[];

const PICKS: readonly Key[] = [vizKeys.picks];

/** `visualizer.settings.updated` says what to load again (`what`). */
function changed(payload: Record<string, unknown>): readonly Key[] {
  switch (payload.what) {
    case "person": {
      const fields = Array.isArray(payload.fields) ? payload.fields : [];
      return [
        vizKeys.settings,
        ...PICKS,
        // Whether it's there at all is also in the session, and lists leave out the kinds that are switched off.
        ...(fields.includes("enabled") ? [queryKeys.me] : []),
        ...(fields.includes("disabled_categories") ? [vizKeys.presets] : []),
      ];
    }
    case "device":
      return [typeof payload.device_id === "string" ? vizKeys.device(payload.device_id) : vizKeys.devices];
    case "presets":
    case "marks":
      return [vizKeys.presets, ...PICKS];
    case "collections":
      return [vizKeys.collections, ...PICKS];
    case "rules":
      return [vizKeys.rules, ...PICKS];
    case "timelines":
      return [vizKeys.timelines, ...PICKS];
    // Lights went on or off, or an administrator changed one; an overlay was made, changed or taken back.
    case "lights":
      return [vizKeys.lights];
    case "overlays":
      return [vizKeys.overlays, vizKeys.sessions];
    default:
      return [];
  }
}

/** The query keys an event makes stale. */
export function staleKeys(event: Pick<RealtimeEvent, "type" | "payload">): readonly Key[] {
  switch (event.type) {
    case "visualizer.settings.updated":
      return changed(event.payload ?? {});
    case "visualizer.session.updated":
    case "visualizer.companion.connected":
    case "visualizer.companion.disconnected":
      return [vizKeys.sessions];
    case "visualizer.analysis.ready":
      return [vizKeys.analysis];
    default:
      return []; // what opened, closed or changed on a device: nothing a page keeps
  }
}

/** A handler for `visualizer.*` events that batches refreshes (one per `delayMs`). */
export function visualizerEventHandler(queryClient: QueryClient, delayMs = 500): { handle: (event: RealtimeEvent) => void; resync: () => void; stop: () => void } {
  const pending = new Map<string, Key>();
  let timer: ReturnType<typeof setTimeout> | null = null;
  const flush = () => {
    timer = null;
    for (const key of pending.values()) void queryClient.invalidateQueries({ queryKey: [...key] });
    pending.clear();
  };
  return {
    handle(event) {
      if (!event.type.startsWith("visualizer.")) return;
      heardLive(event); // somebody may want this device's picture
      heardVizEvent(event); // the player's picture: timelines that changed
      for (const key of staleKeys(event)) pending.set(JSON.stringify(key), key);
      if (pending.size && timer === null) timer = setTimeout(flush, delayMs);
    },
    resync() {
      void queryClient.invalidateQueries({ queryKey: vizKeys.all });
      heardVizEvent(null);
    },
    stop() {
      if (timer !== null) clearTimeout(timer);
      timer = null;
      pending.clear();
    },
  };
}
