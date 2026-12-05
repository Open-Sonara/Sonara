import { QueryClient } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { availableParts, QUALITY_PARTS } from "@/components/quality/track/quality-section";
import type { QualityPart } from "@/components/quality/track/types";
import type { Permission } from "@/lib/api/types";
import { PERMISSIONS } from "@/lib/api/types";
import { notificationTarget } from "@/lib/notifications/notifications";
import { appliedLink, TEMPLATE_KINDS, TEMPLATE_PERMISSIONS, templateKindLabel } from "@/lib/templates/templates";
import { qualityJobsApi, qualityKeys, qualityQuery } from "./api";
import { flowQualityProfiles, qualityProfileHint, qualityProfileOptionKeys, qualityProfileOptionsApi } from "./flow";
import { activeQualitySection, BUILT_PAGES, canUseQuality, QUALITY_SECTIONS, type QualityPageKey, visibleSections } from "./nav";
import { qualityEventHandler, staleKeys } from "./realtime";
import { QUALITY_JOB_ACTIVE, QUALITY_JOB_STATES, QUALITY_REALTIME_EVENTS } from "./types";

const calls: { method: string; path: string; body?: unknown }[] = [];
vi.mock("@/lib/api/client", () => {
  const record =
    (method: string) =>
    (path: string, bodyOrOptions?: unknown) => {
      calls.push({ method, path, body: method === "get" || method === "delete" ? undefined : bodyOrOptions });
      return Promise.resolve({});
    };
  return { api: { get: record("get"), post: record("post"), put: record("put"), patch: record("patch"), delete: record("delete") } };
});

beforeEach(() => {
  calls.length = 0;
});

afterEach(() => {
  vi.useRealTimers();
});

const user = (...permissions: Permission[]) => ({ permissions });
const ID = "0193a2b4-0000-7000-8000-000000000001";

describe("quality client", () => {
  it("builds query strings without empty values, repeating array keys", () => {
    expect(qualityQuery({ kind: "upgrade", state: undefined, track_id: "", cursor: null, limit: 50 })).toBe("?kind=upgrade&limit=50");
    expect(qualityQuery({ track_id: ["a", "b"], active: true })).toBe("?track_id=a&track_id=b&active=true");
    expect(qualityQuery({})).toBe("");
  });

  it("calls the documented job endpoints", async () => {
    await qualityJobsApi.list({ kind: "analyze", active: true });
    await qualityJobsApi.list();
    await qualityJobsApi.get(ID);
    await qualityJobsApi.cancel(ID);
    await qualityJobsApi.pause(ID);
    await qualityJobsApi.resume(ID);
    await qualityJobsApi.confirm(ID);
    await qualityProfileOptionsApi.list();
    expect(calls).toEqual([
      { method: "get", path: "/quality/jobs?kind=analyze&active=true" },
      { method: "get", path: "/quality/jobs" },
      { method: "get", path: `/quality/jobs/${ID}` },
      { method: "post", path: `/quality/jobs/${ID}/cancel`, body: undefined },
      { method: "post", path: `/quality/jobs/${ID}/pause`, body: undefined },
      { method: "post", path: `/quality/jobs/${ID}/resume`, body: undefined },
      { method: "post", path: `/quality/jobs/${ID}/confirm`, body: undefined },
      { method: "get", path: "/quality/profiles" },
    ]);
  });

  it("keeps every query under one root so a reconnect refreshes all of them", () => {
    const keys: (readonly unknown[])[] = [
      qualityKeys.jobs,
      qualityKeys.jobList({ kind: "upgrade" }),
      qualityKeys.job(ID),
      qualityKeys.track(ID),
      qualityKeys.overview,
      qualityKeys.candidates,
      qualityKeys.reviews,
      qualityKeys.backups,
      qualityProfileOptionKeys.list,
    ];
    for (const key of keys) expect(key[0]).toBe(qualityKeys.all[0]);
    expect(qualityKeys.jobList({}).slice(0, 2)).toEqual([...qualityKeys.jobs]);
    expect(qualityKeys.job(ID).slice(0, 2)).toEqual([...qualityKeys.jobs]);
  });

  it("lists active job states as a subset of the states", () => {
    for (const state of QUALITY_JOB_ACTIVE) expect(QUALITY_JOB_STATES).toContain(state);
    expect(QUALITY_JOB_ACTIVE).not.toContain("completed");
  });

  it("hints official and server profiles in the Flow picker", () => {
    expect(qualityProfileHint({ scope: "system", official_key: "lossless_preferred" })).toBe("Official");
    expect(qualityProfileHint({ scope: "system", official_key: null })).toBe("Server profile");
    expect(qualityProfileHint({ scope: "personal", official_key: null })).toBeUndefined();
  });

  it("offers only shared profiles in the Flow picker (what Set quality profile accepts)", () => {
    const items = [
      { id: "a", scope: "system" as const },
      { id: "b", scope: "personal" as const },
      { id: "c", scope: "system" as const },
    ];
    expect(flowQualityProfiles(items).map((p) => p.id)).toEqual(["a", "c"]);
  });
});

describe("quality permissions", () => {
  it("knows both permissions", () => {
    expect(PERMISSIONS).toContain("quality.use");
    expect(PERMISSIONS).toContain("quality.manage");
  });

  it("opens the center with quality.use, as the server requires (quality.manage alone doesn't)", () => {
    expect(canUseQuality(user("quality.use"))).toBe(true);
    expect(canUseQuality(user("quality.use", "quality.manage"))).toBe(true);
    expect(canUseQuality(user("quality.manage"))).toBe(false);
    expect(canUseQuality(user("library.view", "library.stream"))).toBe(false);
    expect(canUseQuality(null)).toBe(false);
  });
});

describe("quality navigation", () => {
  const all = new Set<QualityPageKey>(QUALITY_SECTIONS.map((s) => s.key));

  it("lists the spec's sections once each, under /quality", () => {
    expect(QUALITY_SECTIONS).toHaveLength(14);
    expect(new Set(QUALITY_SECTIONS.map((s) => s.key)).size).toBe(14);
    expect(new Set(QUALITY_SECTIONS.map((s) => s.href)).size).toBe(14);
    for (const s of QUALITY_SECTIONS) expect(s.href === "/quality" || s.href.startsWith("/quality/")).toBe(true);
  });

  it("lists only built sections: QP's profiles for everyone with quality.use, its settings for administrators", () => {
    expect(BUILT_PAGES.has("profiles")).toBe(true);
    expect(BUILT_PAGES.has("settings")).toBe(true);
    const admin = visibleSections(user("quality.use", "system.manage")).map((s) => s.key);
    expect(admin).toEqual(QUALITY_SECTIONS.filter((s) => BUILT_PAGES.has(s.key)).map((s) => s.key));
    expect(admin).toContain("profiles");
    expect(admin).toContain("settings");
    expect(visibleSections(user("quality.use")).map((s) => s.key)).not.toContain("settings");
    expect(visibleSections(user("library.view"))).toEqual([]);
    for (const key of BUILT_PAGES) expect(all.has(key)).toBe(true);
    expect(visibleSections(user("quality.use", "system.manage"), new Set())).toEqual([]);
    // QU's pages, QS's Storage optimization, QX's Overview and Upgrade History, QL's Backup Manager
    for (const key of ["upgrades", "fallbacks", "watchlist", "mastering", "storage", "overview", "history", "backups"] as const) expect(BUILT_PAGES.has(key)).toBe(true);
    expect(visibleSections(user("quality.use")).map((s) => s.key)).toEqual(expect.arrayContaining(["storage", "overview", "history", "backups"]));
  });

  it("lists built sections in order, hiding administrator ones without system.manage", () => {
    const built = new Set<QualityPageKey>(["settings", "profiles", "overview"]);
    expect(visibleSections(user("quality.use"), built).map((s) => s.key)).toEqual(["overview", "profiles"]);
    expect(visibleSections(user("quality.use", "system.manage"), built).map((s) => s.key)).toEqual(["overview", "profiles", "settings"]);
    expect(visibleSections(user("library.view"), all)).toEqual([]);
  });

  it("matches the longest section, and the overview only exactly", () => {
    const sections = visibleSections(user("quality.use", "system.manage"), all);
    expect(activeQualitySection("/quality", sections)).toBe("/quality");
    expect(activeQualitySection("/quality/", sections)).toBe("/quality");
    expect(activeQualitySection("/quality/upgrades/abc", sections)).toBe("/quality/upgrades");
    expect(activeQualitySection("/quality/compare", sections)).toBeNull();
    expect(activeQualitySection("/quality", sections.filter((s) => s.key !== "overview"))).toBeNull();
  });
});

describe("quality live updates", () => {
  it("knows which queries an event makes stale", () => {
    expect(staleKeys({ type: "quality.progress", payload: { job_id: ID, progress: 0.5 } })).toEqual([]);
    expect(staleKeys({ type: "quality.job_updated", payload: { job_id: ID, state: "running", track_id: "t1" } })).toEqual([qualityKeys.jobs]);
    expect(staleKeys({ type: "quality.job_updated", payload: { job_id: ID, state: "completed", track_id: "t1" } })).toEqual([qualityKeys.jobs, qualityKeys.overview, qualityKeys.track("t1")]);
    expect(staleKeys({ type: "quality.status_changed", payload: { count: 2, track_ids: ["a", "b", 3] } })).toEqual([qualityKeys.overview, qualityKeys.track("a"), qualityKeys.track("b")]);
    expect(staleKeys({ type: "quality.candidates_changed", payload: { track_ids: ["a"] } })).toContainEqual(qualityKeys.candidates);
    expect(staleKeys({ type: "quality.review_changed", payload: {} })).toEqual([qualityKeys.reviews, qualityKeys.overview]);
    expect(staleKeys({ type: "quality.backup_updated", payload: { track_id: "t1" } })).toEqual([qualityKeys.backups, qualityKeys.track("t1")]);
    expect(staleKeys({ type: "collection.updated", payload: {} })).toEqual([]);
  });

  it("handles every server event type", () => {
    for (const type of QUALITY_REALTIME_EVENTS.filter((t) => t !== "quality.progress")) {
      expect(staleKeys({ type, payload: { state: "completed", track_id: "t" } }).length, type).toBeGreaterThan(0);
    }
  });

  it("batches a burst of events into one refresh round and applies progress at once", () => {
    vi.useFakeTimers();
    const client = new QueryClient();
    client.setQueryData(qualityKeys.job(ID), { id: ID, state: "queued", step: null, progress: null });
    const invalidate = vi.spyOn(client, "invalidateQueries").mockResolvedValue();
    const handler = qualityEventHandler(client, 1000);
    for (let i = 0; i < 50; i++) handler.handle({ type: "quality.status_changed", payload: { track_ids: ["t1"] } });
    handler.handle({ type: "quality.progress", payload: { job_id: ID, progress: 0.4, state: "running", step: "analyzing" } });
    handler.handle({ type: "collection.updated", payload: {} });
    expect(client.getQueryData(qualityKeys.job(ID))).toMatchObject({ progress: 0.4, state: "running", step: "analyzing" });
    expect(invalidate).not.toHaveBeenCalled();
    vi.advanceTimersByTime(1000);
    const keys = invalidate.mock.calls.map(([arg]) => JSON.stringify((arg as { queryKey: unknown }).queryKey));
    expect(keys.sort()).toEqual([JSON.stringify(qualityKeys.overview), JSON.stringify(qualityKeys.track("t1"))].sort());
    handler.resync();
    expect(invalidate).toHaveBeenLastCalledWith({ queryKey: qualityKeys.all });
    handler.handle({ type: "quality.review_changed", payload: {} });
    handler.stop();
    vi.advanceTimersByTime(5000);
    expect(invalidate).toHaveBeenCalledTimes(3);
  });
});

describe("the track page's Quality section", () => {
  it("shows only available parts, in order, the history (which always works) last", () => {
    expect(QUALITY_PARTS.map((p) => p.heading)).toHaveLength(6);
    expect(QUALITY_PARTS.at(-1)?.heading).toBe("History");
    for (const heading of ["Quality profile", "Upgrades", "Assets and backups", "Storage and playback", "History"]) expect(availableParts().map((p) => p.heading)).toContain(heading);
    expect(availableParts()).toEqual(QUALITY_PARTS.filter((p) => p.available));
  });

  it("keeps only available parts, in order", () => {
    const part = (heading: string, available: boolean): QualityPart => ({ heading, available, Component: () => null });
    expect(availableParts([part("A", true), part("B", false), part("C", true)]).map((p) => p.heading)).toEqual(["A", "C"]);
  });
});

describe("quality in shared registries", () => {
  it("offers quality profile templates to people with quality.use", () => {
    expect(TEMPLATE_KINDS).toContain("quality_profile");
    expect(TEMPLATE_PERMISSIONS.quality_profile).toBe("quality.use");
    expect(templateKindLabel("quality_profile")).toBe("Quality profile");
    expect(appliedLink({ kind: "quality_profile", name: "Mine" })).toMatchObject({ href: "/quality/profiles" });
  });

  it("opens quality notifications on the recording, else the Quality center", () => {
    expect(notificationTarget({ category: "quality", data: { track_id: ID } })).toBe(`/tracks/${ID}`);
    expect(notificationTarget({ category: "quality", data: {} })).toBe("/quality");
  });
});
