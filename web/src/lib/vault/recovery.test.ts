import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { R_IDS } from "@/components/vault/recovery/restore-fixtures";
import { progressPercent } from "./job-progress";
import { vaultKeys } from "./realtime";
import { HELD, checkLabel, recoveryModeApi, recoveryModeKeys, restoreTestKeys, restoreTestsApi, stepStatus, testRefusal, testRunning, testStatus, throughputText } from "./recovery";

describe("recovery mode and restore test clients", () => {
  beforeEach(() => {
    vi.stubGlobal("fetch", vi.fn<typeof fetch>(async () => new Response(JSON.stringify({ active: false }), { status: 200, headers: { "Content-Type": "application/json" } })));
  });
  afterEach(() => vi.unstubAllGlobals());

  const call = (n = 0) => vi.mocked(fetch).mock.calls[n];

  it("approves with the confirmation the server asks for", async () => {
    await recoveryModeApi.approve();
    expect(String(call()?.[0])).toBe("/api/v1/vault/recovery-mode/approve");
    expect(JSON.parse(String((call()?.[1] as RequestInit).body))).toEqual({ confirm: true });
    await recoveryModeApi.checks();
    expect(String(call(1)?.[0])).toBe("/api/v1/vault/recovery-mode/checks");
  });

  it("starts a test of a point with a scope, and lists tests by status", async () => {
    await restoreTestsApi.start(R_IDS.point, "sample_media");
    expect(JSON.parse(String((call()?.[1] as RequestInit).body))).toEqual({ point_id: R_IDS.point, scope: "sample_media" });
    await restoreTestsApi.list("not_available", "c1");
    const url = new URL(String(call(1)?.[0]), "http://x");
    expect(url.pathname).toBe("/api/v1/vault/restore-tests");
    expect(url.searchParams.get("status")).toBe("not_available");
    expect(url.searchParams.get("cursor")).toBe("c1");
  });

  it("keeps its queries under the Vault's key", () => {
    expect(recoveryModeKeys.state[0]).toBe(vaultKeys.all[0]);
    expect(restoreTestKeys.one(R_IDS.test).slice(0, 2)).toEqual([...restoreTestKeys.all]);
  });
});

describe("recovery logic", () => {
  it("names step and check states", () => {
    expect(stepStatus("attention")).toEqual({ label: "Needs attention", tone: "warning" });
    expect(stepStatus("not_available").label).toBe("Not checked");
    expect(stepStatus("something_new").label).toBe("something new");
    expect(checkLabel("playlist_references")).toBe("Playlist entries point at recordings");
    expect(checkLabel("brand_new")).toBe("brand new");
  });

  it("explains restore tests that can't run or didn't start", () => {
    expect(testStatus("not_available").label).toBe("Couldn’t run here");
    expect(testRunning("queued")).toBe(true);
    expect(testRunning("passed")).toBe(false);
    expect(testRefusal("no_database")).toMatch(/no database/);
    expect(testRefusal("something")).toBeNull();
    expect(throughputText(2_097_152, (n) => `${n / 1_048_576} MB`)).toBe("2 MB/s");
    expect(throughputText(0, String)).toBeNull();
    expect(throughputText(null, String)).toBeNull();
  });

  it("lists what recovery mode holds", () => {
    expect(HELD.join(" ")).toMatch(/Flow/);
    expect(HELD.join(" ")).toMatch(/Downloads/);
    expect(HELD.join(" ")).toMatch(/Notifications/);
  });

  it("reads a job's progress when it says how far it is", () => {
    expect(progressPercent({ done: 3, total: 4 })).toBe(75);
    expect(progressPercent({ done: 3 })).toBeNull();
    expect(progressPercent(null)).toBeNull();
  });
});
