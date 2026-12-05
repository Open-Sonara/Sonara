import { describe, expect, it } from "vitest";
import type { SyncRun } from "@/lib/api/types";
import {
  ACQUISITION_INFO,
  SUB_ENTRY_STATUS,
  countsSummary,
  describeCron,
  scheduleLabel,
  syncPollInterval,
  syncRunSummary,
  validateCron,
  validateSubscriptionForm,
} from "./format";

const run = (over: Partial<SyncRun> = {}): SyncRun => ({
  id: "r1",
  trigger: "manual",
  state: "completed",
  added: 0,
  removed: 0,
  reordered: 0,
  matched: 0,
  queued: 0,
  unavailable: 0,
  error: null,
  created_at: "2026-11-27T20:00:00Z",
  started_at: null,
  finished_at: null,
  ...over,
});

describe("schedule labels", () => {
  it("labels presets, manual and custom schedules", () => {
    expect(scheduleLabel("daily")).toBe("Daily");
    expect(scheduleLabel("every_6_hours")).toBe("Every 6 hours");
    expect(scheduleLabel("manual")).toBe("Manual only");
    expect(scheduleLabel("custom", "0 6 * * 1")).toBe("Every Monday at 06:00");
    expect(scheduleLabel("custom", null)).toBe("Custom schedule");
  });
});

describe("cron validation", () => {
  it("accepts valid expressions and shortcuts", () => {
    for (const ok of ["0 */6 * * *", "*/15 * * * *", "30 2 * * 1-5", "0 0 1 * *", "0 9 * jan,jul mon", "5,35 */2 * * 0,6", "@daily", "0 6 * * 7"]) {
      expect(validateCron(ok), ok).toBeNull();
    }
  });

  it("explains what is wrong", () => {
    expect(validateCron("")).toMatch(/Enter a cron/);
    expect(validateCron("0 6 * *")).toMatch(/five fields/);
    expect(validateCron("99 * * * *")).toMatch(/minute must be 0–59/);
    expect(validateCron("0 24 * * *")).toMatch(/hour must be 0–23/);
    expect(validateCron("0 0 0 * *")).toMatch(/day of month must be 1–31/);
    expect(validateCron("0 0 * 13 *")).toMatch(/month must be 1–12/);
    expect(validateCron("0 0 * * 9")).toMatch(/day of week must be 0–7/);
    expect(validateCron("*/0 * * * *")).toMatch(/step/);
    expect(validateCron("0 10-2 * * *")).toMatch(/backwards/);
    expect(validateCron("@sometimes")).toMatch(/Unknown shortcut/);
  });

  it("describes common patterns in words", () => {
    expect(describeCron("*/15 * * * *")).toBe("Every 15 minutes");
    expect(describeCron("0 * * * *")).toBe("Every hour at :00");
    expect(describeCron("0 */6 * * *")).toBe("Every 6 hours at :00");
    expect(describeCron("30 2 * * *")).toBe("Every day at 02:30");
    expect(describeCron("0 7 * * 1-5")).toBe("Weekdays at 07:00");
    expect(describeCron("0 10 * * sat,sun")).toBe("Weekends at 10:00");
    expect(describeCron("0 18 * * 1,4")).toBe("Monday and Thursday at 18:00");
    expect(describeCron("0 3 15 * *")).toBe("Monthly on day 15 at 03:00");
    expect(describeCron("@weekly")).toBe("Every Sunday at 00:00");
    expect(describeCron("0 0 1 1 *")).toBe("Custom schedule (0 0 1 1 *)");
  });
});

describe("statuses and sync runs", () => {
  it("words entry statuses", () => {
    expect(SUB_ENTRY_STATUS.awaiting_approval.label).toBe("Waiting for approval");
    expect(SUB_ENTRY_STATUS.removed.label).toBe("Removed from the source");
    // Sonara Watch's wishlist mode and status have plain words, not raw values.
    expect(SUB_ENTRY_STATUS.wishlisted.label).toBe("On your wishlist");
    expect(ACQUISITION_INFO.wishlist.label).toBe("Add to my wishlist");
  });

  it("summarises counts and runs", () => {
    expect(countsSummary({ matched: 12, acquiring: 3, unavailable: 1 })).toBe("12 in library · 3 downloading · 1 unavailable");
    expect(countsSummary({})).toBeNull();
    expect(syncRunSummary(run({ added: 3, removed: 1, queued: 2 }))).toBe("3 added · 1 removed · 2 queued for download");
    expect(syncRunSummary(run())).toBe("No changes");
    expect(syncRunSummary(run({ matched: 2, videos_linked: 12 }))).toBe("2 matched · 12 videos linked");
    expect(countsSummary({ matched: 4, wishlisted: 2 })).toBe("4 in library · 2 on your wishlist");
    expect(syncRunSummary(run({ metadata_changed: 2, replaced: 1, newly_available: 3 }))).toBe("2 changed at the source · 1 replaced · 3 available again");
    expect(syncRunSummary(run({ state: "failed" }))).toBe("—");
    expect(syncRunSummary(run({ state: "running" }))).toBe("Checking the source…");
  });

  it("polls only while a sync is queued or running", () => {
    expect(syncPollInterval([run({ state: "queued" })])).toBe(2000);
    expect(syncPollInterval([run({ state: "running" }), run()])).toBe(2000);
    expect(syncPollInterval([run(), run({ state: "failed" })])).toBe(false);
    expect(syncPollInterval(undefined)).toBe(false);
  });
});

describe("subscription form validation", () => {
  const base = { url: "https://www.youtube.com/playlist?list=PL123", schedule: "daily" as const, cron: "", min_duration_s: null, max_duration_s: null, max_entries: 500 };

  it("accepts a valid form", () => {
    expect(validateSubscriptionForm(base, { requireUrl: true })).toEqual({});
  });

  it("checks the URL, cron, durations and entry limit", () => {
    // Any web address may be a feed (the server reads it); other text isn't a link.
    expect(validateSubscriptionForm({ ...base, url: "https://example.com/podcast.xml" }, { requireUrl: true })).toEqual({});
    expect(validateSubscriptionForm({ ...base, url: "example.com/feed" }, { requireUrl: true })).toHaveProperty("url");
    expect(validateSubscriptionForm({ ...base, url: "ftp://example.com/feed" }, { requireUrl: true })).toHaveProperty("url");
    expect(validateSubscriptionForm({ ...base, url: "https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M" }, { requireUrl: true })).toEqual({});
    expect(validateSubscriptionForm({ ...base, url: "" }, { requireUrl: false })).toEqual({});
    expect(validateSubscriptionForm({ ...base, schedule: "custom", cron: "61 * * * *" }, { requireUrl: true })).toHaveProperty("cron");
    expect(validateSubscriptionForm({ ...base, min_duration_s: 300, max_duration_s: 60 }, { requireUrl: true })).toHaveProperty("max_duration_s");
    expect(validateSubscriptionForm({ ...base, max_entries: 0 }, { requireUrl: true })).toHaveProperty("max_entries");
    expect(validateSubscriptionForm({ ...base, min_duration_s: -1 }, { requireUrl: true })).toHaveProperty("min_duration_s");
  });
});
