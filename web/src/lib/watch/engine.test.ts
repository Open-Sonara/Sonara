import { beforeEach, describe, expect, it, vi } from "vitest";
import { capabilityLabel, ENROLLMENT_ACTION_LABELS, engineApi, engineKeys, followSummary, HEALTH_LABELS, HEALTH_TONES, usageLine, usageShare, watchEnrollmentProblems } from "./engine";
import { watchKeys } from "./api";

const calls: { method: string; path: string; body?: unknown }[] = [];
vi.mock("@/lib/api/client", () => {
  const record =
    (method: string) =>
    (path: string, bodyOrOptions?: unknown) => {
      calls.push({ method, path, body: method === "get" || method === "delete" ? undefined : bodyOrOptions });
      return Promise.resolve(path.startsWith("/watch/artists?") ? { items: [], next_cursor: null } : {});
    };
  return { api: { get: record("get"), post: record("post"), put: record("put"), patch: record("patch"), delete: record("delete") } };
});

beforeEach(() => {
  calls.length = 0;
});

const ID = "0193a2b4-0000-7000-8000-000000000001";

describe("watch engine client", () => {
  it("follows, monitors and changes follows through /watch/artists", async () => {
    await engineApi.artists({ followed: true, monitored: false, q: "a b", cursor: null });
    await engineApi.follow({ artist_id: ID, follow: false, monitor: {} });
    await engineApi.update(ID, { followed: false });
    await engineApi.pause(ID);
    await engineApi.resume(ID);
    await engineApi.refresh(ID);
    await engineApi.remove(ID);
    expect(calls).toEqual([
      { method: "get", path: "/watch/artists?followed=true&monitored=false&q=a+b" },
      { method: "post", path: "/watch/artists", body: { artist_id: ID, follow: false, monitor: {} } },
      { method: "patch", path: `/watch/artists/${ID}`, body: { followed: false } },
      { method: "post", path: `/watch/artists/${ID}/pause`, body: undefined },
      { method: "post", path: `/watch/artists/${ID}/resume`, body: undefined },
      { method: "post", path: `/watch/artists/${ID}/refresh`, body: undefined },
      { method: "delete", path: `/watch/artists/${ID}` },
    ]);
  });

  it("finds a library artist's row by its id, and none when there is none", async () => {
    expect(await engineApi.artistRow(ID)).toBeNull();
    expect(calls).toEqual([{ method: "get", path: `/watch/artists?artist_id=${ID}&limit=1` }]);
  });

  it("monitors releases, reads providers, usage and enrollment candidates", async () => {
    await engineApi.release(ID);
    await engineApi.monitorRelease(ID);
    await engineApi.pauseRelease(ID);
    await engineApi.resumeRelease(ID);
    await engineApi.refreshRelease(ID);
    await engineApi.unmonitorRelease(ID);
    await engineApi.providers();
    await engineApi.usage(7);
    await engineApi.candidates();
    expect(calls.map((c) => `${c.method} ${c.path}`)).toEqual([
      `get /watch/releases/${ID}/monitoring`,
      `post /watch/releases/${ID}/monitor`,
      `post /watch/releases/${ID}/pause`,
      `post /watch/releases/${ID}/resume`,
      `post /watch/releases/${ID}/refresh`,
      `delete /watch/releases/${ID}/monitor`,
      "get /watch/providers",
      "get /watch/provider-usage?days=7",
      "get /watch/enrollment/candidates?limit=50",
    ]);
    expect(calls[1]?.body).toEqual({});
  });

  it("keeps every key under Watch's roots, so the real-time resync refreshes them", () => {
    const keys = [engineKeys.artists(), engineKeys.artist(ID), engineKeys.release(ID), engineKeys.providers, engineKeys.usage(7), engineKeys.candidates];
    for (const key of keys) expect(key[0]).toBe(watchKeys.all[0]);
    expect(engineKeys.artist(ID).slice(0, 2)).toEqual([...watchKeys.artists]);
    expect(engineKeys.release(ID).slice(0, 2)).toEqual([...watchKeys.releases]);
  });
});

describe("watch engine words", () => {
  it("says how much of a provider's daily cap is used", () => {
    expect(usageLine(12, 2000)).toBe("12 of 2,000 today");
    expect(usageLine(3, null)).toBe("3 today (no daily cap of its own)");
    expect(usageLine(0, 0)).toBe("Turned off for monitoring (daily cap 0)");
    expect(usageShare(50, 200)).toBe(0.25);
    expect(usageShare(500, 200)).toBe(1);
    expect(usageShare(5, null)).toBeNull();
    expect(usageShare(5, 0)).toBeNull();
  });

  it("labels every health, enrollment action and capability", () => {
    for (const health of ["ok", "degraded", "failing", "blocked", "unused"] as const) {
      expect(HEALTH_LABELS[health]).toBeTruthy();
      expect(HEALTH_TONES[health]).toBeTruthy();
    }
    expect(Object.keys(ENROLLMENT_ACTION_LABELS).sort()).toEqual(["enroll", "over_limit", "propose"]);
    expect(capabilityLabel("upcoming_releases")).toBe("Announced releases");
    expect(capabilityLabel("something_new")).toBe("something new");
  });

  it("puts following and monitoring in words, apart", () => {
    expect(followSummary({ followed: true, monitoring_state: "off", monitoring_paused_reason: null })).toBe("Following · not monitored");
    expect(followSummary({ followed: false, monitoring_state: "active", monitoring_paused_reason: null })).toBe("Not following · monitored");
    expect(followSummary({ followed: true, monitoring_state: "paused", monitoring_paused_reason: "person" })).toBe("Following · monitoring paused");
    expect(followSummary({ followed: true, monitoring_state: "paused", monitoring_paused_reason: "cap" })).toContain("over this server");
  });

  it("checks Watch's enrollment rules like the server", () => {
    expect(watchEnrollmentProblems({ top_artists: 10, min_minutes: 60 })).toEqual({});
    expect(watchEnrollmentProblems({ top_artists: null, min_minutes: null })).toEqual({});
    expect(Object.keys(watchEnrollmentProblems({ top_artists: 0, min_minutes: 1.5 })).sort()).toEqual(["min_minutes", "top_artists"]);
    expect(watchEnrollmentProblems({ top_artists: 501 })).toHaveProperty("top_artists");
  });
});
