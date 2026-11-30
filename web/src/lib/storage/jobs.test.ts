import { describe, expect, it } from "vitest";
import {
  actionConfirm,
  canStart,
  destinationVerdict,
  formatJobProgress,
  jobActions,
  jobPercent,
  jobPollInterval,
  jobTitle,
  listPollInterval,
  selectionComplete,
  selectionSummary,
  startBlocker,
} from "./jobs";
import type { JobEstimate, JobState } from "./types";

const counts = { items_total: 3000, items_done: 1204, items_failed: 3, items_skipped: 12, bytes_total: 4 * 1024 ** 3, bytes_done: 1.5 * 1024 ** 3 };
const estimate = (over: Partial<JobEstimate> = {}): JobEstimate => ({
  items: 10,
  bytes: 2 * 1024 ** 3,
  by_source: [],
  destination: { free_bytes: 50 * 1024 ** 3, quota_left: null, ok: true },
  already_there: 0,
  problems: [],
  sample: [],
  ...over,
});

describe("which actions a job offers", () => {
  const job = (state: JobState, items_done = 0, delete_source = false) => ({ state, items_done, delete_source });

  it("follows the state machine", () => {
    expect(jobActions("migration", job("estimating"))).toEqual(["cancel"]);
    expect(jobActions("migration", job("ready"))).toEqual(["start", "cancel"]);
    expect(jobActions("migration", job("scheduled"))).toEqual(["start", "cancel"]);
    expect(jobActions("migration", job("running", 5))).toEqual(["pause", "cancel"]);
    expect(jobActions("migration", job("pausing", 5))).toEqual(["cancel"]);
    expect(jobActions("migration", job("paused", 5))).toEqual(["resume", "cancel", "rollback"]);
    expect(jobActions("migration", job("completed", 5))).toEqual(["rollback"]);
    expect(jobActions("migration", job("rolling_back", 5))).toEqual([]);
    expect(jobActions("migration", job("rolled_back", 5))).toEqual([]);
  });

  it("offers rollback only for migrations that moved something and kept the sources", () => {
    expect(jobActions("migration", job("completed", 0))).toEqual([]);
    expect(jobActions("migration", job("completed", 5, true))).toEqual([]);
    expect(jobActions("replication", job("completed", 5))).toEqual([]);
    expect(jobActions("replication", job("paused", 5))).toEqual(["resume", "cancel"]);
  });

  it("asks before cancelling and rolling back, and says what happens", () => {
    expect(actionConfirm("migration", "start", { items_done: 0 })).toBeNull();
    expect(actionConfirm("migration", "cancel", { items_done: 0 })?.description).toMatch(/Nothing has been moved yet/);
    expect(actionConfirm("migration", "cancel", { items_done: 2 })?.description).toMatch(/2 files already moved stay on the destination/);
    expect(actionConfirm("replication", "cancel", { items_done: 2 })?.description).toMatch(/Copies already made are kept/);
    expect(actionConfirm("migration", "rollback", { items_done: 2 })?.description).toMatch(/switched back to its old copy/);
  });
});

describe("polling", () => {
  it("follows busy jobs closely and scheduled ones loosely", () => {
    expect(jobPollInterval("estimating")).toBe(2_000);
    expect(jobPollInterval("running")).toBe(2_000);
    expect(jobPollInterval("scheduled")).toBe(30_000);
    expect(jobPollInterval("completed")).toBe(false);
    expect(jobPollInterval(undefined)).toBe(false);
    expect(listPollInterval([{ state: "completed" }, { state: "running" }])).toBe(3_000);
    expect(listPollInterval([{ state: "paused" }])).toBe(false);
  });
});

describe("progress", () => {
  it("counts by bytes when sizes are known, else by files", () => {
    expect(jobPercent(counts)).toBe(37);
    expect(jobPercent({ ...counts, bytes_total: 0, bytes_done: 0 })).toBe(40);
    expect(jobPercent({ items_total: 0, items_done: 0, items_failed: 0, items_skipped: 0, bytes_total: 0, bytes_done: 0 })).toBeNull();
  });

  it("puts it in words", () => {
    expect(formatJobProgress(counts)).toBe("1,204 of 3,000 files · 1.5 GB of 4.0 GB · 3 failed · 12 skipped");
    expect(formatJobProgress({ items_total: 1, items_done: 0, items_failed: 0, items_skipped: 0, bytes_total: 0, bytes_done: 0 })).toBe("0 of 1 file");
  });

  it("names a job by what it does when it has no name", () => {
    expect(jobTitle("migration", { name: null, destination: { id: "d", name: "Archive", tier: "archive" } })).toBe("Move to Archive");
    expect(jobTitle("replication", { name: "  ", destination: { id: "d", name: "B2", tier: "warm" } })).toBe("Copy to B2");
    expect(jobTitle("migration", { name: "Tiering", destination: { id: "d", name: "B2", tier: "warm" } })).toBe("Tiering");
  });
});

describe("selections", () => {
  it("summarizes what a job covers", () => {
    expect(selectionSummary({ kind: "albums", ids: ["a", "b", "c"] })).toBe("3 albums");
    expect(selectionSummary({ kind: "tracks", ids: ["a"] })).toBe("1 track");
    expect(selectionSummary({ kind: "all", filters: { all: [] } })).toBe("Everything, filtered");
    expect(selectionSummary({ kind: "library_roots", ids: ["r"] })).toBe("1 library folder");
    expect(selectionComplete({ kind: "artists", ids: [] })).toBe(false);
    expect(selectionComplete({ kind: "all" })).toBe(true);
  });
});

describe("estimates", () => {
  it("says whether the destination has room", () => {
    expect(destinationVerdict(estimate()).text).toBe("Needs 2.0 GB; 50.0 GB free.");
    expect(destinationVerdict(estimate({ destination: { free_bytes: null, quota_left: null, ok: true } })).text).toMatch(/doesn’t report free space/);
    const full = destinationVerdict(estimate({ destination: { free_bytes: 1024 ** 3, quota_left: null, ok: false } }));
    expect(full.ok).toBe(false);
    expect(full.text).toBe("Not enough room: needs 2.0 GB, has 1.0 GB free.");
  });

  it("allows starting only with something to do and room for it", () => {
    expect(canStart({ state: "ready", estimate: estimate() })).toBe(true);
    expect(canStart({ state: "ready", estimate: null })).toBe(true);
    expect(canStart({ state: "estimating", estimate: null })).toBe(false);
    expect(canStart({ state: "ready", estimate: estimate({ items: 0, already_there: 4 }) })).toBe(false);
    expect(startBlocker({ state: "ready", estimate: estimate({ items: 0, already_there: 4 }) })).toBe("Everything selected is already there.");
    expect(startBlocker({ state: "ready", estimate: estimate({ destination: { free_bytes: 0, quota_left: null, ok: false } }) })).toMatch(/doesn’t have room/);
  });
});
