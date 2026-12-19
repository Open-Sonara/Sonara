import { describe, expect, it } from "vitest";
import { extension } from "./fixtures";
import { isAwaited, lastDays } from "./use-extensions";

describe("what modules add", () => {
  it("counts the last 30 days with today in them, also over a change of the clocks", () => {
    expect(lastDays("2026-12-18")).toEqual({ from: "2026-11-19", to: "2026-12-18" });
    expect(lastDays("2026-04-10")).toEqual({ from: "2026-03-12", to: "2026-04-10" });
    expect(lastDays("2028-03-01")).toEqual({ from: "2028-02-01", to: "2028-03-01" });
  });

  it("waits only for a number that's on and can be asked", () => {
    const on = { kind: "metric", personal: true, allowed: true } as const;
    expect(isAwaited(extension(on))).toBe(true);
    expect(isAwaited(extension({ ...on, computed_at: "2026-12-18T08:00:00+00:00" }))).toBe(false);
    expect(isAwaited(extension({ ...on, warning: { code: "module_error", message: "It didn’t answer." } }))).toBe(false);
    expect(isAwaited(extension({ ...on, available: false, problem: "disabled" }))).toBe(false);
    expect(isAwaited(extension({ ...on, allowed: false }))).toBe(false);
    expect(isAwaited(extension({ ...on, kind: "widget" }))).toBe(false);
    expect(isAwaited(extension({ ...on, personal: false }))).toBe(false);
  });
});
