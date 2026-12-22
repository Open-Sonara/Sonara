import { QueryClient } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { queryKeys } from "@/lib/api/query-keys";
import type { RealtimeEvent } from "@/lib/realtime/client";
import { vizKeys } from "./keys";
import { staleKeys, visualizerEventHandler } from "./realtime";

const event = (type: string, payload: Record<string, unknown> = {}) => ({ type, payload }) as unknown as RealtimeEvent;
const changed = (payload: Record<string, unknown>) => staleKeys(event("visualizer.settings.updated", payload));

describe("visualizer.* events", () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => vi.useRealTimers());

  it("know what they make stale", () => {
    expect(changed({ what: "person", fields: ["palette"] })).toEqual([vizKeys.settings, vizKeys.picks]);
    expect(changed({ what: "person", fields: ["enabled", "disabled_categories"] })).toEqual([vizKeys.settings, vizKeys.picks, queryKeys.me, vizKeys.presets]);
    expect(changed({ what: "device", device_id: "d" })).toEqual([vizKeys.device("d")]);
    expect(changed({ what: "marks", preset_ref: "builtin:aurora" })).toEqual([vizKeys.presets, vizKeys.picks]);
    expect(changed({ what: "rules" })).toEqual([vizKeys.rules, vizKeys.picks]);
    expect(changed({ what: "lights" })).toEqual([vizKeys.lights]);
    expect(changed({ what: "overlays", overlay_id: "o" })).toEqual([vizKeys.overlays, vizKeys.sessions]);
    expect(changed({ what: "something new" })).toEqual([]);
    expect(staleKeys(event("visualizer.companion.connected"))).toEqual([vizKeys.sessions]);
    expect(staleKeys(event("visualizer.analysis.ready"))).toEqual([vizKeys.analysis]);
    expect(staleKeys(event("visualizer.started"))).toEqual([]);
  });

  it("refresh once for many events, and what a page keeps is under the keys they refresh", () => {
    const client = new QueryClient();
    const invalidate = vi.spyOn(client, "invalidateQueries").mockResolvedValue();
    const handler = visualizerEventHandler(client, 500);
    handler.handle(event("visualizer.settings.updated", { what: "presets" }));
    handler.handle(event("visualizer.settings.updated", { what: "marks" }));
    handler.handle(event("insights.updated"));
    expect(invalidate).not.toHaveBeenCalled();
    vi.advanceTimersByTime(500);
    expect(invalidate.mock.calls.map(([f]) => f?.queryKey)).toEqual([[...vizKeys.presets], [...vizKeys.picks]]);
    for (const key of [vizKeys.presetList({ favorite: true }), vizKeys.preset("builtin:aurora")]) expect(key.slice(0, 2)).toEqual([...vizKeys.presets]);
    handler.resync();
    expect(invalidate).toHaveBeenLastCalledWith({ queryKey: vizKeys.all });
    handler.handle(event("visualizer.settings.updated", { what: "presets" }));
    handler.stop();
    vi.advanceTimersByTime(1000);
    expect(invalidate).toHaveBeenCalledTimes(3);
  });
});
