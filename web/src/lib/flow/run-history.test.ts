import { describe, expect, it } from "vitest";
import { flattenExecutionPages, historyHref, nextExecutionCursor, parseStateFilter } from "./run-history";
import type { FlowExecutionSummary } from "./types";

const run = (id: string): FlowExecutionSummary => ({
  id,
  workflow: { id: "w", name: "Tag new tracks" },
  version: 1,
  state: "completed",
  reason: null,
  test: false,
  trigger: { kind: "event", label: "Track imported" },
  started_at: "2026-11-29T10:00:00Z",
  finished_at: "2026-11-29T10:00:02Z",
  duration_ms: 2000,
  steps_total: 3,
  steps_failed: 0,
  depth: 0,
});

describe("run history pages", () => {
  it("joins cursor pages and lists an execution that shifted onto the next page once", () => {
    const pages = [
      { items: [run("c"), run("b")], next_cursor: "b" },
      { items: [run("b"), run("a")], next_cursor: null },
    ];
    expect(flattenExecutionPages(pages).map((e) => e.id)).toEqual(["c", "b", "a"]);
    expect(flattenExecutionPages(undefined)).toEqual([]);
  });

  it("stops at the last page", () => {
    expect(nextExecutionCursor({ items: [], next_cursor: "abc" })).toBe("abc");
    expect(nextExecutionCursor({ items: [], next_cursor: null })).toBeUndefined();
    expect(nextExecutionCursor({ items: [], next_cursor: "" })).toBeUndefined();
    expect(nextExecutionCursor(undefined)).toBeUndefined();
  });

  it("reads and writes the state filter in the address", () => {
    expect(parseStateFilter("failed")).toBe("failed");
    expect(parseStateFilter("awaiting_approval")).toBe("awaiting_approval");
    expect(parseStateFilter("nonsense")).toBe("all");
    expect(parseStateFilter(null)).toBe("all");
    expect(historyHref("/flow/runs", "all")).toBe("/flow/runs");
    expect(historyHref("/flow/w1/runs", "failed")).toBe("/flow/w1/runs?state=failed");
  });
});
