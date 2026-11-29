import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";
import { EMPTY_GRAPH, type FlowGraph } from "@/lib/flow/types";
import { useAutosave } from "./use-autosave";

const saveDraft = vi.fn();
const get = vi.fn();
vi.mock("@/lib/flow/api", () => ({ flowApi: { saveDraft: (...args: unknown[]) => saveDraft(...args), get: (...args: unknown[]) => get(...args) } }));

const graphWith = (label: string): FlowGraph => ({
  ...EMPTY_GRAPH,
  nodes: [{ id: "n1", type: "trigger.manual", label, position: { x: 0, y: 0 }, config: {}, group: null, disabled: false }],
});

beforeEach(() => {
  vi.useFakeTimers();
  saveDraft.mockReset();
  get.mockReset();
});
afterEach(() => vi.useRealTimers());

function setup(initial: FlowGraph) {
  const onValidation = vi.fn();
  const hook = renderHook(({ graph }) => useAutosave({ workflowId: "w1", graph, initialRevision: 3, enabled: true, onValidation }), { initialProps: { graph: initial } });
  return { ...hook, onValidation };
}

describe("useAutosave", () => {
  it("saves after a pause, with the revision it was based on, and reports validation", async () => {
    const start = graphWith("a");
    saveDraft.mockResolvedValue({ revision: 4, validation: { errors: [], warnings: [] } });
    const { result, rerender, onValidation } = setup(start);
    expect(result.current.dirty).toBe(false);
    const next = graphWith("b");
    rerender({ graph: next });
    expect(result.current.dirty).toBe(true);
    expect(saveDraft).not.toHaveBeenCalled();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000);
    });
    expect(saveDraft).toHaveBeenCalledWith("w1", next, 3);
    expect(result.current.status).toBe("saved");
    expect(result.current.dirty).toBe(false);
    expect(onValidation).toHaveBeenCalledWith({ errors: [], warnings: [] });

    const third = graphWith("c");
    rerender({ graph: third });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000);
    });
    expect(saveDraft).toHaveBeenLastCalledWith("w1", third, 4);
  });

  it("debounces typing into one save", async () => {
    saveDraft.mockResolvedValue({ revision: 4, validation: { errors: [], warnings: [] } });
    const { rerender } = setup(graphWith(""));
    for (const text of ["H", "He", "Hel", "Hell", "Hello"]) {
      rerender({ graph: graphWith(text) });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(200);
      });
    }
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000);
    });
    expect(saveDraft).toHaveBeenCalledTimes(1);
    expect((saveDraft.mock.calls[0][1] as FlowGraph).nodes[0].label).toBe("Hello");
  });

  it("stops on a stale revision until the person chooses, then overwrites with the server's revision", async () => {
    saveDraft.mockRejectedValueOnce(new ApiError({ status: 409, code: "conflict", message: "stale", details: { revision: 9 } }));
    const { result, rerender } = setup(graphWith("a"));
    const mine = graphWith("mine");
    rerender({ graph: mine });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000);
    });
    expect(result.current.status).toBe("conflict");
    expect(result.current.dirty).toBe(true);
    // No automatic retries while the conflict is open.
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10_000);
    });
    expect(saveDraft).toHaveBeenCalledTimes(1);

    saveDraft.mockResolvedValueOnce({ revision: 10, validation: { errors: [], warnings: [] } });
    await act(async () => {
      expect(await result.current.overwrite()).toBe(true);
    });
    expect(saveDraft).toHaveBeenLastCalledWith("w1", mine, 9);
    expect(result.current.status).toBe("saved");
    expect(result.current.dirty).toBe(false);
  });

  it("shows an error and tries again later when a save fails", async () => {
    saveDraft.mockRejectedValueOnce(new ApiError({ status: 0, code: "network_error", message: "offline" }));
    saveDraft.mockResolvedValueOnce({ revision: 4, validation: { errors: [], warnings: [] } });
    const { result, rerender } = setup(graphWith("a"));
    rerender({ graph: graphWith("b") });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1000);
    });
    expect(result.current.status).toBe("error");
    await act(async () => {
      await vi.advanceTimersByTimeAsync(5000);
    });
    expect(saveDraft).toHaveBeenCalledTimes(2);
    expect(result.current.status).toBe("saved");
  });

  it("flush saves right away and reports whether the server has the graph", async () => {
    saveDraft.mockResolvedValue({ revision: 4, validation: { errors: [], warnings: [] } });
    const { result, rerender } = setup(graphWith("a"));
    await act(async () => {
      expect(await result.current.flush()).toBe(true);
    });
    expect(saveDraft).not.toHaveBeenCalled(); // nothing to save
    rerender({ graph: graphWith("b") });
    await act(async () => {
      expect(await result.current.flush()).toBe(true);
    });
    expect(saveDraft).toHaveBeenCalledTimes(1);
  });
});
