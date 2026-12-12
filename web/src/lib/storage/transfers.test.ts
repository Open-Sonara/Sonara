import { describe, expect, it } from "vitest";
import { costText, durationText, isWaitingNote, itemSource, mediaChoice, mediaFor, money, selectionSummary } from "./jobs";
import { contentTypesFor, draftToPayload, emptyDraft, excludedContentTypes, takesConditions } from "./rules";
import { EMPTY_LIMITS, TRANSFER_KINDS, limitsOf, limitsSummary, pauseBody, validateBackgroundSettings, windowText, withLimits } from "./transfers";
import type { JobCostEstimate, StorageBackgroundSettings } from "./types";

const settings = (over: Partial<StorageBackgroundSettings> = {}): StorageBackgroundSettings => ({ enabled: true, timezone: "UTC", total_mbps: null, kinds: {}, ...over });

describe("background transfer settings", () => {
  it("lists every kind with what applies to it", () => {
    expect(TRANSFER_KINDS.map((k) => k.kind)).toEqual(["replication", "migration", "scanning", "metadata", "fingerprinting", "analysis", "backups", "restores", "cache_warming"]);
    expect(TRANSFER_KINDS.find((k) => k.kind === "replication")?.options).toContain("max_jobs");
    expect(TRANSFER_KINDS.find((k) => k.kind === "metadata")?.options).toEqual(["mbps"]);
    expect(TRANSFER_KINDS.find((k) => k.kind === "backups")?.options).toEqual(["mbps", "max_jobs", "window", "pause_streams"]);
    expect(TRANSFER_KINDS.find((k) => k.kind === "restores")?.options).toEqual(["mbps"]);
  });

  it("keeps only kinds with limits", () => {
    const one = withLimits(settings(), "replication", { mbps: 10 });
    expect(one.kinds).toEqual({ replication: { ...EMPTY_LIMITS, mbps: 10 } });
    expect(withLimits(one, "replication", { mbps: null }).kinds).toEqual({});
    expect(limitsOf(one, "analysis")).toEqual(EMPTY_LIMITS);
  });

  it("validates like the server", () => {
    expect(validateBackgroundSettings(settings())).toEqual({});
    const bad = settings({
      timezone: " ",
      total_mbps: 0,
      kinds: {
        replication: { ...EMPTY_LIMITS, mbps: -1, max_jobs: 0, window_start: "22:00", window_end: null },
        migration: { ...EMPTY_LIMITS, window_start: "25:00", window_end: "06:00" },
        scanning: { ...EMPTY_LIMITS, window_start: "06:00", window_end: "06:00" },
      },
    });
    const errors = validateBackgroundSettings(bad);
    expect(Object.keys(errors).sort()).toEqual(
      ["kinds.migration.window", "kinds.replication.max_jobs", "kinds.replication.mbps", "kinds.replication.window", "kinds.scanning.window", "timezone", "total_mbps"].sort(),
    );
  });

  it("describes windows and limits", () => {
    expect(windowText({ window_start: "22:00", window_end: "06:00" })).toBe("22:00–06:00 (ends the next day)");
    expect(windowText({ window_start: null, window_end: null })).toBeNull();
    const l = { ...EMPTY_LIMITS, mbps: 10, max_jobs: 2, window_start: "01:00", window_end: "05:00", pause_during_remote_streams: true };
    expect(limitsSummary(l, ["mbps", "max_jobs", "window", "pause_streams"])).toBe("up to 10 Mbps · 2 jobs at once · only 01:00–05:00 · waits during remote streams");
    expect(limitsSummary(l, ["mbps"])).toBe("up to 10 Mbps");
    expect(limitsSummary(EMPTY_LIMITS, ["mbps"])).toBe("No limits");
  });

  it("builds pause requests", () => {
    const now = Date.UTC(2026, 11, 1, 12);
    expect(pauseBody([], "resumed", 1, " ", now)).toEqual({ kinds: null, until: null, until_next_billing_period: false, reason: "" });
    expect(pauseBody(["replication"], "hours", 3, "Budget", now)).toEqual({
      kinds: ["replication"],
      until: new Date(now + 3 * 3_600_000).toISOString(),
      until_next_billing_period: false,
      reason: "Budget",
    });
    expect(pauseBody([], "billing_period", 1, "", now).until_next_billing_period).toBe(true);
  });
});

describe("jobs with videos, costs and waits", () => {
  it("summarizes media in selections", () => {
    expect(selectionSummary({ kind: "all", media: ["video"] })).toBe("Everything, music videos only");
    expect(selectionSummary({ kind: "albums", ids: ["a"], media: ["audio", "video"], variants: true })).toBe("1 album, with music videos, with streaming variants");
    expect(mediaChoice({})).toBe("audio");
    expect(mediaChoice({ media: ["audio", "video"] })).toBe("both");
    expect(mediaFor("audio")).toBeUndefined();
    expect(mediaFor("both")).toEqual(["audio", "video"]);
  });

  it("says how long and how much, always as an estimate", () => {
    expect(durationText({ duration_s: 9000, rate_mbps: 8 })).toBe("About 2 h 30 min at 8 Mbps.");
    expect(durationText({ duration_s: 30, rate_mbps: 100 })).toBe("About 1 min at 100 Mbps.");
    expect(durationText({ duration_s: null, rate_mbps: null })).toMatch(/no background bandwidth limit/);
    expect(money(0.004, "EUR")).toBe("0.0040 EUR");
    expect(money(12.5, null)).toBe("12.50");
    const cost: JobCostEstimate = { currency: "USD", upload: 0, download: 0, requests: 0.02, requests_class_a: 10, requests_class_b: 20, one_time: 1.5, storage_per_month: 0.3, estimated: true, notice: "", notes: [] };
    expect(costText(cost)).toBe("About 1.50 USD once and 0.30 USD a month to keep.");
  });

  it("tells waits from errors and names the videos folder", () => {
    expect(isWaitingNote("Waiting: Library replication runs between 22:00 and 06:00 (UTC).")).toBe(true);
    expect(isWaitingNote("The destination is unavailable.")).toBe(false);
    expect(isWaitingNote(null)).toBe(false);
    expect(itemSource({ source: null, asset_type: "video" })).toBe("Videos folder");
    expect(itemSource({ source: { id: "x", name: "NAS" }, asset_type: "audio" })).toBe("NAS");
  });
});

describe("rules for music videos", () => {
  it("copy and move rules take audio, lossless and video files only", () => {
    expect(contentTypesFor("replicate").map((c) => c.value)).toEqual(["lossless", "audio", "video"]);
    expect(contentTypesFor("migrate").map((c) => c.value)).toEqual(["lossless", "audio", "video"]);
    expect(excludedContentTypes("replicate").find((e) => e.info.value === "backups")?.reason).toMatch(/Copy and move rules work on/);
  });

  it("video rules send no conditions", () => {
    const draft = { ...emptyDraft(), action: "replicate" as const, content_type: "video" as const, schedule: "on_import" as const };
    expect(takesConditions(draft)).toBe(false);
    expect(draftToPayload(draft).conditions).toBeNull();
    expect(takesConditions({ action: "place", content_type: "video" })).toBe(true);
  });
});
