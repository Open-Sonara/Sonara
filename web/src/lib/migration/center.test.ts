import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";
import { migrationKeys } from "./api";
import { BUILT, composedPages } from "./built/center";
import { candidates, centerApi, centerKeys, commonActions, describeReview, durationWords, etaText, isNotSupported, jobTone, PER_ITEM_ACTIONS, plural, speedText, wizardHref } from "./center";
import { staleKeys } from "./realtime";
import type { ReviewAction } from "./types";

const { calls, answers } = vi.hoisted(() => ({ calls: [] as { method: string; path: string; body?: unknown; query?: Record<string, unknown> }[], answers: new Map<string, unknown>() }));

vi.mock("@/lib/api/client", async (original) => {
  const actual = await original<typeof import("@/lib/api/client")>();
  const call =
    (method: string, hasBody: boolean) =>
    (path: string, a?: unknown, b?: unknown): Promise<unknown> => {
      const options = (hasBody ? b : a) as { query?: Record<string, unknown> } | undefined;
      calls.push({ method, path, body: hasBody ? a : undefined, query: options?.query });
      return Promise.resolve(answers.get(`${method} ${path}`) ?? {});
    };
  return { ...actual, api: { get: call("GET", false), post: call("POST", true), put: call("PUT", true), patch: call("PATCH", true), delete: call("DELETE", false) } };
});

const JOB = "0193a2b4-0000-7000-8000-00000000j001";
const PLAN = "0193a2b4-0000-7000-8000-00000000p001";

beforeEach(() => {
  calls.length = 0;
  answers.clear();
});

describe("time left and speed", () => {
  it("estimates only once measured, and says why otherwise", () => {
    expect(etaText({ eta_seconds: 150, eta_reason: null })).toBe("About 3 minutes left");
    expect(etaText({ eta_seconds: null, eta_reason: "measuring" })).toMatch(/^Measuring the speed/);
    expect(etaText({ eta_seconds: null, eta_reason: "unknown_total" })).toMatch(/didn’t say how much/);
    expect(etaText({ eta_seconds: null, eta_reason: "transfer_not_measured" })).toMatch(/transfer speed is measured/);
    expect(etaText({ eta_seconds: null, eta_reason: "not_running" })).toBeNull();
    expect(etaText({ eta_seconds: null, eta_reason: null })).toBeNull();
  });

  it("writes durations in words", () => {
    expect(durationWords(45)).toBe("less than a minute");
    expect(durationWords(60)).toBe("1 minute");
    expect(durationWords(125)).toBe("2 minutes");
    expect(durationWords(3600)).toBe("1 hour");
    expect(durationWords(5400)).toBe("1 hour 30 minutes");
    expect(durationWords(7260)).toBe("2 hours 1 minute");
  });

  it("writes the speed, never without a measurement", () => {
    expect(speedText(null)).toBeNull();
    expect(speedText({ records_per_s: 2.345, bytes_per_s: null, samples: 6, span_s: 40 })).toBe("2.3 records a second");
    expect(speedText({ records_per_s: 1234.4, bytes_per_s: null, samples: 6, span_s: 40 })).toBe("1,234 records a second");
  });

  it("gives job states a tone", () => {
    expect(jobTone("completed")).toBe("good");
    expect(jobTone("completed_with_errors")).toBe("warning");
    expect(jobTone("ready")).toBe("warning");
    expect(jobTone("failed")).toBe("bad");
    expect(jobTone("running")).toBe("neutral");
  });
});

describe("review helpers", () => {
  it("offers for several items only the actions every one has, never per-item choices", () => {
    const a = { actions: ["confirm", "choose", "skip", "create_wishlist"] as ReviewAction[] };
    const b = { actions: ["confirm", "search", "skip"] as ReviewAction[] };
    expect(commonActions([])).toEqual([]);
    expect(commonActions([a, b])).toEqual(["confirm", "skip", "defer"]);
    expect(commonActions([a])).toEqual(["confirm", "skip", "defer", "create_wishlist"]);
    for (const action of PER_ITEM_ACTIONS) expect(commonActions([{ actions: [action] }])).not.toContain(action);
  });

  it("describes an item from its payload", () => {
    expect(describeReview({ kind: "unmatched_recording", source_key: "t1", payload: { title: "Song", artists: ["A", "B"], album: "LP" } })).toEqual({ title: "Song", detail: "A, B · LP" });
    expect(describeReview({ kind: "user_mapping_conflict", source_key: "u9", payload: { display_name: "Erin", reason: "Not mapped" } })).toEqual({ title: "Erin", detail: "Not mapped" });
    expect(describeReview({ kind: "unresolved_path", source_key: "k", payload: { artist: "  " } })).toEqual({ title: "k", detail: null });
  });

  it("reads the candidates offered for an item and ignores malformed ones", () => {
    const item = { payload: { candidates: [{ dest_id: "t-1", title: "One", artists: ["A", 3], duration_ms: 1000 }, { track_id: "t-2" }, { title: "no id" }, null, "x"] } };
    expect(candidates(item)).toEqual([
      { dest_type: "track", dest_id: "t-1", title: "One", artists: ["A"], album: null, duration_ms: 1000 },
      { dest_type: "track", dest_id: "t-2", title: null, artists: [], album: null, duration_ms: null },
    ]);
    expect(candidates({ payload: {} })).toEqual([]);
  });
});

describe("small helpers", () => {
  it("counts, links drafts and recognises unbuilt answers", () => {
    expect(plural(1, "record")).toBe("1 record");
    expect(plural(1200, "match", "matches")).toBe("1,200 matches");
    expect(wizardHref(PLAN)).toBe(`/migration/new?plan=${PLAN}`);
    expect(isNotSupported(new ApiError({ status: 501, code: "not_supported", message: "x" }))).toBe(true);
    expect(isNotSupported(new ApiError({ status: 500, code: "internal_error", message: "x" }))).toBe(false);
    expect(isNotSupported(new Error("x"))).toBe(false);
  });
});

describe("the center's client", () => {
  it("keeps a job's metrics and a draft's wizard under the keys real-time events refresh", () => {
    const metrics = centerKeys.metrics(JOB);
    expect(metrics.slice(0, migrationKeys.job(JOB).length)).toEqual([...migrationKeys.job(JOB)]);
    expect(staleKeys({ type: "migration.progress", payload: { job_id: JOB, state: "running" } })).toContainEqual(migrationKeys.job(JOB));
    expect(centerKeys.wizard(PLAN).slice(0, migrationKeys.plan(PLAN).length)).toEqual([...migrationKeys.plan(PLAN)]);
    expect(centerKeys.overview(true).slice(0, 2)).toEqual([...migrationKeys.overview]);
  });

  it("calls the documented routes", async () => {
    await centerApi.overview(true);
    await centerApi.overview();
    await centerApi.metrics(JOB);
    await centerApi.advance(PLAN, "warnings", { job_id: JOB, acknowledged: true });
    await centerApi.bulkResolve(["r1", "r2"], "skip");
    await centerApi.claimLink(PLAN, "user/1", { email: null, expires_in_hours: 24 });
    await centerApi.reviewCounts(true);
    expect(calls).toEqual([
      { method: "GET", path: "/migration/overview", body: undefined, query: { everyone: true } },
      { method: "GET", path: "/migration/overview", body: undefined, query: { everyone: undefined } },
      { method: "GET", path: `/migration/jobs/${JOB}/metrics`, body: undefined, query: undefined },
      { method: "POST", path: `/migration/plans/${PLAN}/wizard`, body: { step: "warnings", data: { job_id: JOB, acknowledged: true } }, query: undefined },
      { method: "POST", path: "/migration/reviews/resolve", body: { ids: ["r1", "r2"], action: "skip", data: {} }, query: undefined },
      { method: "POST", path: `/migration/plans/${PLAN}/user-mappings/user%2F1/claim-link`, body: { email: null, expires_in_hours: 24 }, query: undefined },
      { method: "GET", path: "/migration/reviews/counts", body: undefined, query: { everyone: true } },
    ]);
  });

  it("saves settings by replacing the whole group with the changes merged in", async () => {
    answers.set("GET /settings/migration", { batch_size: 200, allow_loopback: false, other: 1 });
    await centerApi.saveSettings({ allow_loopback: true });
    expect(calls.at(-1)).toEqual({ method: "PUT", path: "/settings/migration", body: { batch_size: 200, allow_loopback: true, other: 1 }, query: undefined });
  });
});

describe("the center's pages", () => {
  it("lists its own pages, and the ones made of another builder's part only while that part works", () => {
    expect(BUILT).toEqual(expect.arrayContaining(["overview", "new", "jobs", "plans", "sources", "reviews", "history", "settings"]));
    expect(BUILT).not.toContain("exports");
    expect(composedPages({ sync: false, report: false, rollback: false })).toEqual([]);
    expect(composedPages({ sync: true, report: false, rollback: true })).toEqual(["sync", "rollback"]);
    expect(composedPages({ sync: true, report: true, rollback: true })).toEqual(["sync", "reports", "rollback"]);
  });
});
