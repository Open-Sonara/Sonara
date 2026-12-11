import { QueryClient } from "@tanstack/react-query";
import { afterEach, describe, expect, it, vi } from "vitest";
import { staleKeys, vaultEventHandler, vaultKeys } from "./realtime";

const event = (type: string, payload: Record<string, unknown> = {}) => ({ type, payload });

describe("vault realtime", () => {
  afterEach(() => vi.useRealTimers());

  it("refreshes only the job while it runs, and the lists once it settles", () => {
    expect(staleKeys(event("vault.job", { job_id: "j", status: "running", point_id: "p" }))).toEqual([vaultKeys.job("j")]);
    expect(staleKeys(event("vault.job", { job_id: "j", status: "completed", point_id: "p" }))).toEqual([
      vaultKeys.job("j"),
      vaultKeys.jobs,
      vaultKeys.overview,
      vaultKeys.point("p"),
      vaultKeys.points,
    ]);
    expect(staleKeys(event("vault.alert"))).toEqual([vaultKeys.alerts, vaultKeys.health, vaultKeys.overview]);
    expect(staleKeys(event("vault.bin"))).toEqual([vaultKeys.bin]);
    expect(staleKeys(event("vault.unknown"))).toEqual([]);
  });

  it("batches refreshes and ignores other channels", () => {
    vi.useFakeTimers();
    const client = new QueryClient();
    const invalidate = vi.spyOn(client, "invalidateQueries").mockResolvedValue();
    const handler = vaultEventHandler(client, 500);
    handler.handle(event("vault.point", { point_id: "p" }));
    handler.handle(event("vault.point", { point_id: "p" }));
    handler.handle(event("migration.progress", { job_id: "x" }));
    expect(invalidate).not.toHaveBeenCalled();
    vi.advanceTimersByTime(500);
    expect(invalidate.mock.calls.map((call) => call[0]?.queryKey)).toEqual([[...vaultKeys.points], [...vaultKeys.overview], [...vaultKeys.point("p")]]);
    handler.resync();
    expect(invalidate).toHaveBeenLastCalledWith({ queryKey: vaultKeys.all });
    handler.stop();
  });
});
