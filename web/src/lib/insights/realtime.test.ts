import { QueryClient } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { RealtimeEvent } from "@/lib/realtime/client";
import { insightsKeys } from "./keys";
import { insightsEventHandler, staleKeys } from "./realtime";

const event = (type: string, payload: Record<string, unknown> = {}) => ({ type, payload }) as unknown as RealtimeEvent;

describe("insights.* events", () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => vi.useRealTimers());

  it("know what they make stale", () => {
    expect(staleKeys(event("insights.updated"))).toEqual([insightsKeys.numbers, insightsKeys.status]);
    expect(staleKeys(event("insights.dashboard_updated", { dashboard_id: "d" }))).toEqual([insightsKeys.dashboards]);
    expect(staleKeys(event("insights.threshold_reached"))).toEqual([insightsKeys.server]);
    expect(staleKeys(event("insights.job_updated", { kind: "report", status: "running" }))).toEqual([insightsKeys.jobs]);
    expect(staleKeys(event("insights.job_updated", { kind: "report", status: "completed" }))).toEqual([insightsKeys.jobs, insightsKeys.reports]);
    expect(staleKeys(event("insights.something_new"))).toEqual([]);
  });

  it("refresh once for many events, and every number is under the key they refresh", () => {
    const client = new QueryClient();
    const invalidate = vi.spyOn(client, "invalidateQueries").mockResolvedValue();
    const handler = insightsEventHandler(client, 500);
    handler.handle(event("insights.updated"));
    handler.handle(event("insights.updated"));
    handler.handle(event("blend.updated"));
    expect(invalidate).not.toHaveBeenCalled();
    vi.advanceTimersByTime(500);
    expect(invalidate.mock.calls.map(([f]) => f?.queryKey)).toEqual([[...insightsKeys.numbers], [...insightsKeys.status]]);
    for (const key of [insightsKeys.query(null), insightsKeys.items(null), insightsKeys.compare({ period: { preset: "month" } })]) expect(key.slice(0, 2)).toEqual([...insightsKeys.numbers]);
    handler.resync();
    expect(invalidate).toHaveBeenLastCalledWith({ queryKey: insightsKeys.all });
    handler.handle(event("insights.updated"));
    handler.stop();
    vi.advanceTimersByTime(1000);
    expect(invalidate).toHaveBeenCalledTimes(3);
  });
});
