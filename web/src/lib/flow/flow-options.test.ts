import { describe, expect, it } from "vitest";
import { defaultHint, draftToOptions, optionsToDraft, validateFlowSettings, validateOptionsDraft } from "./flow-options";
import type { FlowSettings } from "./types";

const settings: FlowSettings = {
  enabled: true,
  suspended: false,
  max_concurrent: 4,
  max_depth: 3,
  max_actions: 200,
  max_minutes: 60,
  max_runs_per_hour: 60,
  chain_events: false,
  max_loop_items: 500,
  daily_acquisitions: 25,
  daily_insights: 25,
  history_days: 30,
};

describe("workflow options", () => {
  it("starts from the documented defaults and keeps empty values as 'use the server default'", () => {
    const draft = optionsToDraft({});
    expect(draft).toEqual({
      cooldown_s: 0,
      max_runs_per_hour: null,
      chain_events: "default",
      timeout_minutes: null,
      max_actions: null,
      daily_acquisitions: null,
      daily_insights: null,
      concurrency: 1,
      retry_attempts: 0,
      retry_backoff_s: 30,
      on_failure: "stop",
    });
    expect(draftToOptions(draft)).toEqual({
      cooldown_s: 0,
      max_runs_per_hour: null,
      chain_events: null,
      timeout_minutes: null,
      max_actions: null,
      daily_acquisitions: null,
      daily_insights: null,
      concurrency: 1,
      retry: { attempts: 0, backoff_s: 30 },
      on_failure: "stop",
    });
  });

  it("round-trips chosen values", () => {
    const options = { cooldown_s: 120, max_runs_per_hour: 10, chain_events: true, timeout_minutes: 5, max_actions: 50, daily_acquisitions: 3, daily_insights: 2, concurrency: 2, retry: { attempts: 3, backoff_s: 60 }, on_failure: "continue" as const };
    expect(draftToOptions(optionsToDraft(options))).toEqual(options);
    expect(optionsToDraft({ chain_events: false }).chain_events).toBe("block");
  });

  it("checks values against the documented rules and the server's ceilings", () => {
    expect(validateOptionsDraft(optionsToDraft({}), settings)).toEqual({});
    const bad = { ...optionsToDraft({}), cooldown_s: Number.NaN, max_actions: 500, timeout_minutes: 61, concurrency: 5, retry_attempts: 6, retry_backoff_s: 0, max_runs_per_hour: 1.5, daily_acquisitions: -1, daily_insights: 1001 };
    expect(validateOptionsDraft(bad, settings)).toEqual({
      cooldown_s: "Enter a number.",
      max_actions: "Use at most 200.",
      timeout_minutes: "Use at most 60.",
      concurrency: "Use at most 4.",
      retry_attempts: "Use at most 5.",
      retry_backoff_s: "Use at least 1.",
      max_runs_per_hour: "Use a whole number.",
      daily_acquisitions: "Use 0 or more.",
      daily_insights: "Use at most 1,000.",
    });
  });

  it("leaves the ceilings to the server when you can't read the settings", () => {
    expect(validateOptionsDraft({ ...optionsToDraft({}), max_actions: 5000, concurrency: 50 }, null)).toEqual({});
  });
});

describe("server settings", () => {
  it("accepts the defaults and refuses empty or out-of-range numbers", () => {
    expect(validateFlowSettings(settings)).toEqual({});
    expect(validateFlowSettings({ ...settings, max_depth: 0, daily_acquisitions: 0 })).toEqual({});
    expect(validateFlowSettings({ ...settings, max_concurrent: 0, history_days: Number.NaN, max_minutes: 2.5 })).toEqual({
      max_concurrent: "Use at least 1.",
      history_days: "Enter a number.",
      max_minutes: "Use a whole number.",
    });
  });

  it("says what the server default is when it's known", () => {
    expect(defaultHint(60)).toBe("Leave empty to use the server default (60).");
    expect(defaultHint(60, "minutes")).toBe("Leave empty to use the server default (60 minutes).");
    expect(defaultHint(undefined)).toBe("Leave empty to use the server default.");
  });
});
