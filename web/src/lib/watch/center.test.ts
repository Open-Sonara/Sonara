import { describe, expect, it } from "vitest";
import { activityKinds, changeDetailText, dayBound, intervalText, metricText, moveMetric, orderedMetrics, parseCodes, parseHours, shownMetrics } from "./center";
import { WATCH_METRICS } from "./types";

describe("overview widgets", () => {
  it("keep the person's order, drop unknown keys and append new ones", () => {
    const order = orderedMetrics({ widgets: ["pending_approvals", "nope" as never, "monitored_artists"] });
    expect(order.slice(0, 2)).toEqual(["pending_approvals", "monitored_artists"]);
    expect(order).toHaveLength(WATCH_METRICS.length);
    expect(new Set(order).size).toBe(WATCH_METRICS.length);
  });

  it("show only metrics the server computed, without hidden ones (never a fake zero)", () => {
    const shown = shownMetrics({ widgets: { widgets: ["deferred_jobs", "pending_approvals"], hidden: ["deferred_jobs"] }, metrics: { pending_approvals: 0, deferred_jobs: 3, acquisition_opportunities: 2 } });
    expect(shown).toEqual(["pending_approvals", "acquisition_opportunities"]);
  });

  it("move a widget within bounds", () => {
    const order = orderedMetrics(null);
    expect(moveMetric(order, "upcoming_releases", -1).slice(0, 2)).toEqual(["upcoming_releases", "monitored_artists"]);
    expect(moveMetric(order, "monitored_artists", -1)).toEqual(order);
    expect(moveMetric(order, "monitoring_request_usage", 1)).toEqual(order);
  });

  it("say a metric's value", () => {
    expect(metricText(1234)).toBe("1,234");
    expect(metricText(0)).toBe("0");
    expect(metricText({ used: 12, limit: 2000 })).toBe("12 of 2,000");
    expect(metricText({ used: 5 })).toBe("5");
    expect(metricText(null)).toBe("—");
  });
});

describe("activity", () => {
  it("filters by groups of kinds; everything is no filter", () => {
    expect(activityKinds("all")).toEqual([]);
    expect(activityKinds("reminders")).toContain("reminder_created");
    expect(activityKinds("releases")).toEqual(expect.arrayContaining(["release_announced", "addition", "lifecycle"]));
  });

  it("explains a change with its old and new value", () => {
    expect(changeDetailText({ details: { field: "lifecycle", old_value: "announced", new_value: "released" } })).toBe("Status: announced → released");
    expect(changeDetailText({ details: { field: "first_release_date", old_value: null, new_value: "2027-03" } })).toBe("Date: none → 2027-03");
    expect(changeDetailText({ details: { field: "tracks", old_value: [1], new_value: [2] } })).toBeNull();
    expect(changeDetailText({ details: {} })).toBeNull();
  });

  it("turns days into the bounds of the range", () => {
    expect(dayBound("2026-05-01", false)).toBe("2026-05-01T00:00:00Z");
    expect(dayBound("2026-05-01", true)).toBe("2026-05-01T23:59:59.999Z");
    expect(dayBound("", true)).toBeNull();
    expect(dayBound("May 1", false)).toBeNull();
  });
});

describe("settings helpers", () => {
  it("read hour lists and codes", () => {
    expect(parseHours("1, 6 24;72")).toEqual([1, 6, 24, 72]);
    expect(parseHours("1, six")).toBeNull();
    expect(parseHours("  ")).toBeNull();
    expect(parseCodes("de, US  fr;")).toEqual(["de", "US", "fr"]);
    expect(parseCodes("")).toEqual([]);
  });

  it("say refresh intervals", () => {
    expect(intervalText(168)).toBe("Every 7 days");
    expect(intervalText(24)).toBe("Every day");
    expect(intervalText(12)).toBe("Every 12 hours");
    expect(intervalText(1)).toBe("Every hour");
  });
});
