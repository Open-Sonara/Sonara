import { describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/errors";
import { disabledReason, retryUnlessDisabled } from "./api";
import { countLabel, formatDay, formatInstantDay, formatListening, jobProgressText } from "./format";
import { activeTimeMachineSection, BUILT_PAGES, groupedTimeMachineSections, TIME_MACHINE_SECTIONS, type TimeMachinePageKey, visibleTimeMachineSections } from "./nav";
import { staleKeys, timeMachineEventHandler, timeMachineKeys } from "./realtime";

const all = new Set<TimeMachinePageKey>(TIME_MACHINE_SECTIONS.map((s) => s.key));
const listener = { permissions: ["library.stream"] };

describe("time machine nav", () => {
  it("lists only built pages the person may open", () => {
    // W1's pages are built; each area turns its own on, so compare with the built set rather than a fixed list
    const visible = visibleTimeMachineSections(listener).map((s) => s.key);
    expect(visible).toEqual(TIME_MACHINE_SECTIONS.filter((s) => BUILT_PAGES.has(s.key) && !s.permission).map((s) => s.key));
    expect(visible).toEqual(expect.arrayContaining(["overview", "onThisDay", "timeline", "sessions", "soundtracks", "settings"]));
    expect(visibleTimeMachineSections({ permissions: ["library.view"] })).toEqual([]);
    const everything = visibleTimeMachineSections(listener, all).map((s) => s.key);
    expect(everything).not.toContain("library"); // the historical library also needs vault.use
    expect(visibleTimeMachineSections({ permissions: ["library.stream", "vault.use"] }, all).map((s) => s.key)).toContain("library");
    expect(groupedTimeMachineSections(visibleTimeMachineSections(listener, all)).map((g) => g.label)).toEqual(["Explore", "Listen again", "Back then", "Your story", "More"]);
  });

  it("finds the active section", () => {
    const sections = visibleTimeMachineSections(listener, all);
    expect(activeTimeMachineSection("/time-machine", sections)).toBe("/time-machine");
    expect(activeTimeMachineSection("/time-machine/artists/abc", sections)).toBe("/time-machine/artists");
    expect(activeTimeMachineSection("/time-machine/timeline/", sections)).toBe("/time-machine/timeline");
    expect(activeTimeMachineSection("/time-machine-else", sections)).toBeNull();
    expect(new Set(TIME_MACHINE_SECTIONS.map((s) => s.href)).size).toBe(TIME_MACHINE_SECTIONS.length);
  });
});

describe("time machine switch errors", () => {
  it("tells the server's switch from the person's", () => {
    const off = (reason: string) => new ApiError({ status: 409, code: "timemachine_disabled", message: "off", details: { reason } });
    expect(disabledReason(off("server"))).toBe("server");
    expect(disabledReason(off("person"))).toBe("person");
    expect(disabledReason(new ApiError({ status: 409, code: "conflict", message: "x" }))).toBeNull();
    expect(disabledReason(new Error("x"))).toBeNull();
    expect(retryUnlessDisabled(0, off("server"))).toBe(false);
    expect(retryUnlessDisabled(0, new Error("network"))).toBe(true);
    expect(retryUnlessDisabled(2, new Error("network"))).toBe(false);
    expect(retryUnlessDisabled(0, new ApiError({ status: 404, code: "not_found", message: "gone" }))).toBe(false);
    expect(retryUnlessDisabled(0, new ApiError({ status: 403, code: "forbidden", message: "no" }))).toBe(false);
    expect(retryUnlessDisabled(0, new ApiError({ status: 503, code: "unavailable", message: "later" }))).toBe(true);
  });
});

describe("time machine realtime", () => {
  it("maps events to the queries they make stale", () => {
    expect(staleKeys({ type: "timemachine.job.progress", payload: { job_id: "j1", kind: "aggregate", status: "running" } })).toEqual([timeMachineKeys.jobs, timeMachineKeys.overview, timeMachineKeys.job("j1")]);
    expect(staleKeys({ type: "timemachine.job.updated", payload: { job_id: "j2", kind: "mix", status: "completed" } })).toContainEqual(timeMachineKeys.mixes);
    expect(staleKeys({ type: "timemachine.coverage.updated", payload: { data_version: 3 } })).toEqual([timeMachineKeys.all]);
    expect(staleKeys({ type: "timemachine.unknown" })).toEqual([]);
  });

  it("batches refreshes and refetches everything after a reconnect", () => {
    vi.useFakeTimers();
    const invalidateQueries = vi.fn();
    const handler = timeMachineEventHandler({ invalidateQueries } as never, 500);
    handler.handle({ type: "timemachine.job.progress", payload: { job_id: "j1", status: "running" } });
    handler.handle({ type: "timemachine.job.progress", payload: { job_id: "j1", status: "running" } });
    handler.handle({ type: "vault.job", payload: {} });
    expect(invalidateQueries).not.toHaveBeenCalled();
    vi.advanceTimersByTime(500);
    expect(invalidateQueries).toHaveBeenCalledTimes(3);
    handler.resync();
    expect(invalidateQueries).toHaveBeenLastCalledWith({ queryKey: timeMachineKeys.all });
    handler.stop();
    vi.useRealTimers();
  });
});

describe("time machine words", () => {
  it("formats local days as calendar dates", () => {
    expect(formatDay("2025-03-01")).toBe(new Intl.DateTimeFormat(undefined, { dateStyle: "medium" }).format(new Date(2025, 2, 1)));
    expect(formatDay(null)).toBe("—");
    expect(formatDay("2025-3-1")).toBe("—");
    // an instant is the day it was where the reader is, not the UTC day its text starts with
    const late = "2025-03-01T23:30:00Z";
    expect(formatInstantDay(late, "long")).toBe(new Intl.DateTimeFormat(undefined, { dateStyle: "long" }).format(new Date(late)));
    expect(formatInstantDay(null)).toBe("—");
    expect(formatInstantDay("not a time")).toBe("—");
  });

  it("says counts, listening time and job progress", () => {
    expect(countLabel(1, "play")).toBe("1 play");
    expect(countLabel(1234, "play")).toBe("1,234 plays");
    expect(formatListening(45 * 60_000)).toBe("45 min");
    expect(formatListening(125 * 60_000)).toBe("2 h 5 min");
    expect(formatListening(76 * 3_600_000)).toBe("3 days 4 h");
    expect(jobProgressText({ kind: "aggregate", status: "running", progress: { months: 14 }, waiting_for: null })).toBe("Running · 14 months counted");
    expect(jobProgressText({ kind: "aggregate", status: "waiting", progress: {}, waiting_for: "slot" })).toBe("Waiting for another job to finish");
  });
});
