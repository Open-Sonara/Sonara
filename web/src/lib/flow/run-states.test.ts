import { describe, expect, it } from "vitest";
import {
  accessLabel,
  canRetryExecution,
  EXECUTION_STATES,
  executionPollInterval,
  executionStateLabel,
  executionStateTone,
  formatMs,
  isExecutionActive,
  originLabel,
  reasonLabel,
  stepStateLabel,
  stepStateTone,
} from "./run-states";

describe("execution and step states", () => {
  it("labels every execution state the spec lists, with a tone", () => {
    expect(EXECUTION_STATES.map(executionStateLabel)).toEqual([
      "Running",
      "Pending",
      "Waiting",
      "Awaiting approval",
      "Completed",
      "Partially completed",
      "Failed",
      "Timed out",
      "Cancelled",
      "Skipped",
    ]);
    expect(executionStateTone("completed")).toBe("good");
    expect(executionStateTone("partial")).toBe("warning");
    expect(executionStateTone("failed")).toBe("bad");
    expect(executionStateTone("timed_out")).toBe("bad");
    expect(executionStateTone("running")).toBe("active");
    expect(executionStateTone("skipped")).toBe("neutral");
  });

  it("labels steps and makes unknown states readable instead of guessing", () => {
    expect(stepStateLabel("completed")).toBe("Done");
    expect(stepStateTone("failed")).toBe("bad");
    expect(stepStateTone("waiting")).toBe("active");
    expect(executionStateLabel("brand_new_state")).toBe("Brand new state");
    expect(executionStateTone("brand_new_state")).toBe("neutral");
  });

  it("knows which executions are active (cancel, poll) and which can be retried", () => {
    expect(["pending", "running", "waiting", "awaiting_approval"].every(isExecutionActive)).toBe(true);
    expect(["completed", "partial", "failed", "cancelled", "timed_out", "skipped"].some(isExecutionActive)).toBe(false);
    expect(["failed", "cancelled", "timed_out"].every(canRetryExecution)).toBe(true);
    expect(["completed", "partial", "skipped", "running"].some(canRetryExecution)).toBe(false);
  });

  it("polls only while something is still going", () => {
    expect(executionPollInterval(["completed", "running"])).toBe(4000);
    expect(executionPollInterval(["awaiting_approval"], 10_000)).toBe(10_000);
    expect(executionPollInterval(["completed", "failed"])).toBe(false);
    expect(executionPollInterval([])).toBe(false);
  });
});

describe("reasons, origins and access", () => {
  it("explains known reasons and keeps the rest readable", () => {
    expect(reasonLabel("suspended")).toBe("Flow was stopped with the emergency stop");
    expect(reasonLabel("permission_missing")).toMatch(/owner lacks a permission/);
    expect(reasonLabel("limit_reached:actions")).toMatch(/action steps/);
    expect(reasonLabel("limit_reached:something_new")).toBe("Reached a limit (Something new)");
    expect(reasonLabel("odd_code")).toBe("Odd code");
    expect(reasonLabel("Hit the hourly limit 3 hours running")).toBe("Hit the hourly limit 3 hours running");
    expect(reasonLabel(null)).toBeNull();
  });

  it("badges only workflows that came from elsewhere", () => {
    expect(originLabel("user")).toBeNull();
    expect(originLabel("template")).toBe("From a template");
    expect(originLabel("import")).toBe("Imported");
    expect(originLabel("registry")).toBe("From the registry");
    expect(accessLabel("run")).toBe("Can run");
  });
});

describe("formatMs", () => {
  it("formats short and long durations", () => {
    expect(formatMs(null)).toBe("—");
    expect(formatMs(0)).toBe("0 s");
    expect(formatMs(40)).toBe("0.1 s");
    expect(formatMs(420)).toBe("0.4 s");
    expect(formatMs(4200)).toBe("4.2 s");
    expect(formatMs(42_000)).toBe("42 s");
    expect(formatMs(185_000)).toBe("3 min 5 s");
    expect(formatMs(180_000)).toBe("3 min");
    expect(formatMs(7_440_000)).toBe("2 h 4 min");
    expect(formatMs(7_200_000)).toBe("2 h");
  });
});
