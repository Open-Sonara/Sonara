import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";
import { migrationKeys } from "./api";
import { BUILT, composedPages } from "./built/center";
import { actionLabel, bulkLabel, candidateData, candidates, centerApi, centerKeys, commonActions, describeReview, durationWords, etaText, isNotSupported, jobTone, listenPlays, metadataFields, PER_ITEM_ACTIONS, plural, reviewPanel, speedText, wizardHref } from "./center";
import { staleKeys } from "./realtime";
import type { ReviewAction, ReviewKind } from "./types";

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
    const a = { kind: "unmatched_recording" as ReviewKind, actions: ["confirm", "choose", "skip", "create_wishlist"] as ReviewAction[] };
    const b = { kind: "unmatched_recording" as ReviewKind, actions: ["confirm", "search", "skip"] as ReviewAction[] };
    expect(commonActions([])).toEqual([]);
    expect(commonActions([a, b])).toEqual(["confirm", "skip", "defer"]);
    expect(commonActions([a])).toEqual(["confirm", "skip", "defer", "create_wishlist"]);
    for (const action of PER_ITEM_ACTIONS) expect(commonActions([{ kind: "unmatched_recording", actions: [action] }])).not.toContain(action);
  });

  it("decides one at a time what changes values a person should see (the source's metadata, a smart playlist's rules)", () => {
    const recording = { kind: "unmatched_recording" as ReviewKind, actions: ["confirm", "skip"] as ReviewAction[] };
    const metadata = { kind: "metadata_conflict" as ReviewKind, actions: ["choose", "confirm", "skip", "defer"] as ReviewAction[] };
    const smart = { kind: "unsupported_smart_rule" as ReviewKind, actions: ["confirm", "choose", "skip", "defer"] as ReviewAction[] };
    expect(commonActions([recording, metadata])).toEqual(["skip", "defer"]);
    expect(commonActions([smart])).toEqual(["skip", "defer"]);
    // the kind's own words when the selection is of one kind
    expect(bulkLabel([metadata, metadata], "skip")).toBe("Keep Sonara’s values");
    expect(bulkLabel([recording, metadata], "skip")).toBe("Skip");
  });

  it("names each action in the kind's own words", () => {
    expect(actionLabel("unsupported_smart_rule", "confirm")).toBe("Keep without these rules");
    expect(actionLabel("unsupported_smart_rule", "keep_separate")).toBe("Keep as a snapshot");
    expect(actionLabel("metadata_conflict", "confirm")).toBe("Use the source’s values");
    expect(actionLabel("playlist_conflict", "keep_separate")).toBe("Create it beside yours");
    expect(actionLabel("ambiguous_listen", "keep_separate")).toBe("Keep both plays");
    expect(actionLabel("unsupported_quality_rule", "confirm")).toBe("Acknowledge");
    expect(actionLabel("rollback_conflict", "skip")).toBe("Keep it as it is");
    expect(actionLabel("over_limit", "retry")).toBe("Retry once there’s room");
    expect(actionLabel("unmatched_recording", "create_wishlist")).toBe("Add to wishlist");
  });

  it("opens the panel each kind's choice needs, only when there is something to choose", () => {
    const panel = (kind: ReviewKind, actions: ReviewAction[], payload: Record<string, unknown> = {}) => reviewPanel({ kind, actions, payload });
    const artist = { candidates: [{ dest_type: "artist", dest_id: "a-1", title: "Nova" }] };
    expect(panel("unmatched_recording", ["search", "choose", "skip"])).toBe("recording");
    expect(panel("ambiguous_artist", ["choose", "skip"], artist)).toBe("artist");
    expect(panel("ambiguous_artist", ["choose", "skip"])).toBeNull(); // no candidates: nothing to choose from
    expect(panel("conflicting_edition", ["confirm", "choose"], { candidates: [{ dest_type: "album", dest_id: "b-1" }] })).toBe("album");
    expect(panel("metadata_conflict", ["choose", "confirm"], { fields: { title: { source: "A", current: "B" } } })).toBe("metadata");
    expect(panel("unsupported_smart_rule", ["confirm", "choose", "skip"])).toBe("smart");
    expect(panel("playlist_conflict", ["keep_separate", "choose", "skip"])).toBe("playlist");
    expect(panel("playlist_conflict", ["keep_separate", "skip"], { smart: true })).toBeNull();
    expect(panel("ambiguous_listen", ["keep_separate", "choose"], { candidates: [{ event_id: "e-1" }] })).toBe("listen");
    expect(panel("user_mapping_conflict", ["correct_mapping", "skip"])).toBe("account");
    expect(panel("over_limit", ["retry", "skip"])).toBeNull();
  });

  it("reads a metadata conflict's fields and the plays an ambiguous one could be", () => {
    const fields = metadataFields({ payload: { fields: { title: { source: "New", current: "Old" }, year: { source: 2001, current: null }, album: { source: { title: "LP", album_artist: "A" }, current: { title: "LP" } }, bad: 3 } } });
    expect(fields).toEqual([
      { field: "title", label: "Title", source: "New", current: "Old" },
      { field: "year", label: "Year", source: "2001", current: "(empty)" },
      { field: "album", label: "Album", source: "LP — A", current: "LP" },
    ]);
    const plays = listenPlays({ payload: { candidates: [{ event_id: "e-1", started_at: "2026-01-01T10:00:00Z", played_ms: 1000, source: null, native: true }, { title: "no id" }] } });
    expect(plays).toEqual([{ event_id: "e-1", started_at: "2026-01-01T10:00:00Z", played_ms: 1000, duration_ms: null, source: null, native: true }]);
  });

  it("describes an item from its payload", () => {
    expect(describeReview({ kind: "unmatched_recording", source_key: "t1", payload: { title: "Song", artists: ["A", "B"], album: "LP" } })).toEqual({ title: "Song", detail: "A, B · LP" });
    expect(describeReview({ kind: "user_mapping_conflict", source_key: "u9", payload: { display_name: "Erin", reason: "Not mapped" } })).toEqual({ title: "Erin", detail: "Not mapped" });
    expect(describeReview({ kind: "unresolved_path", source_key: "k", payload: { artist: "  " } })).toEqual({ title: "k", detail: null });
    // per kind: names, never bare ids
    expect(describeReview({ kind: "ambiguous_artist", source_key: "artist:nova", payload: { name: "Nova", artist_ids: ["x", "y"], candidates: [{ dest_id: "x", title: "Nova" }, { dest_id: "y", title: "Nova" }] } })).toEqual({
      title: "Nova",
      detail: "2 artists have this name",
    });
    expect(describeReview({ kind: "conflicting_edition", source_key: "album:1", payload: { album: "LP", album_ids: ["x"], candidates: [] } }).title).toBe("LP");
    expect(describeReview({ kind: "metadata_conflict", source_key: "m", payload: { title: "Song", fields: { title: { source: "A", current: "B" }, year: { source: 1, current: 2 } } } })).toEqual({ title: "Song", detail: "Differs: Title, Year" });
    expect(describeReview({ kind: "unsupported_smart_rule", source_key: "s", payload: { name: "Live", untranslated: ["comment contains live"] } })).toEqual({ title: "Live", detail: "Not expressible in Sonara: comment contains live" });
    expect(describeReview({ kind: "playlist_conflict", source_key: "p", payload: { name: "Mix", existing_name: "Mix", entries: 2 } })).toEqual({ title: "Mix", detail: "You already have “Mix” · 2 entries in the source" });
    expect(describeReview({ kind: "unresolved_path", source_key: "f", payload: { file: "a/b.flac", reason: "unmapped_folder" } })).toEqual({ title: "a/b.flac", detail: "No path mapping covers its folder." });
    expect(describeReview({ kind: "rollback_conflict", source_key: "r", payload: { table: "playlists", target_id: "x" } }).title).toBe("A playlist changed since the migration");
  });

  it("reads the candidates offered for an item and ignores malformed ones", () => {
    const item = { payload: { candidates: [{ dest_id: "t-1", title: "One", artists: ["A", 3], duration_ms: 1000 }, { track_id: "t-2" }, { title: "no id" }, null, "x"] } };
    expect(candidates(item)).toEqual([
      { dest_type: "track", dest_id: "t-1", title: "One", artists: ["A"], album: null, duration_ms: 1000, detail: null },
      { dest_type: "track", dest_id: "t-2", title: null, artists: [], album: null, duration_ms: null, detail: null },
    ]);
    expect(candidates({ payload: {} })).toEqual([]);
    expect(candidateData({ dest_type: "track", dest_id: "t-1" })).toEqual({ track_id: "t-1" });
    expect(candidateData({ dest_type: "followed_artist", dest_id: "f-1" })).toEqual({ dest_type: "followed_artist", dest_id: "f-1" });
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
