import { describe, expect, it } from "vitest";
import {
  asSentence,
  cacheReasonLabel,
  cachedFileName,
  capabilityRows,
  corsOriginsError,
  cspMediaOriginsValue,
  describeCachePolicy,
  directCheckVerdict,
  failedStep,
  flavorLabel,
  formatCost,
  formatDurationMs,
  formatPercent,
  healthBuckets,
  healthSummary,
  healthTone,
  hitRatio,
  isRemoteRoot,
  latestStored,
  parseWebOrigins,
  providerLine,
  quotaUsage,
  referenceLines,
  rootPlace,
  stepStatus,
  storageAlerts,
  testReportSummary,
} from "./location-display";
import type { LocationHealth, TestReport } from "./types";

const NOW = new Date("2026-11-30T12:00:00Z");
const health = (over: Partial<LocationHealth>): LocationHealth => ({ status: "healthy", checked_at: null, error: null, unavailable_since: null, ...over });

describe("labels", () => {
  it("names flavors from the server's list, then known names, then a module's adapter key", () => {
    expect(flavorLabel("s3", "r2", [{ kind: "s3", flavor: "r2", label: "R2 (Cloudflare)" }])).toBe("R2 (Cloudflare)");
    expect(flavorLabel("s3", "b2")).toBe("Backblaze B2");
    expect(flavorLabel("local", "nfs")).toBe("NFS share");
    expect(flavorLabel("module", "io.example.webdav:webdav")).toBe("webdav");
    expect(flavorLabel("s3", "something-new")).toBe("something-new");
  });

  it("lists supported capabilities first, in a stable order", () => {
    expect(capabilityRows({ versioning: false, read: true, list: true, presigned_urls: true }).map((r) => r.key)).toEqual(["list", "read", "presigned_urls", "versioning"]);
    expect(capabilityRows({ read: true })[0].label).toBe("Read files");
  });
});

describe("health", () => {
  it("maps each status to a tone", () => {
    expect(healthTone("healthy")).toBe("good");
    expect(healthTone("degraded")).toBe("warning");
    expect(healthTone("unavailable")).toBe("bad");
    expect(healthTone("unknown")).toBe("neutral");
  });

  it("says since when and why a location is unavailable", () => {
    const s = healthSummary(health({ status: "unavailable", unavailable_since: "2026-11-30T09:00:00Z", error: "Connection refused" }), NOW);
    expect(s).toEqual({ label: "Unavailable", tone: "bad", detail: "Became unavailable 3 hours ago: Connection refused" });
    expect(healthSummary(health({ status: "healthy", checked_at: "2026-11-30T11:58:00Z", error: "old error" }), NOW).detail).toBe("Checked 2 minutes ago");
    expect(healthSummary(health({ status: "degraded", error: "Slow answers" }), NOW).detail).toBe("Slow answers");
    expect(healthSummary(health({ status: "unknown" }), NOW)).toEqual({ label: "Not checked yet", tone: "neutral", detail: null });
  });

  it("groups checks into periods with the median response time and flags failures", () => {
    const now = new Date(2026, 10, 30, 13, 30);
    const at = (h: number, m = 0) => new Date(2026, 10, 30, h, m).toISOString();
    const records = [
      { checked_at: at(12, 5), ok: true, latency_ms: 100 },
      { checked_at: at(12, 10), ok: true, latency_ms: 300 },
      { checked_at: at(12, 15), ok: true, latency_ms: 200 },
      { checked_at: at(13, 0), ok: false, latency_ms: null },
      { checked_at: at(6, 0), ok: true, latency_ms: 50 },
      { checked_at: "2020-01-01T00:00:00Z", ok: false, latency_ms: null },
    ];
    const week = healthBuckets(records, 7, now);
    expect(week).toHaveLength(28);
    const last = week[week.length - 1];
    expect(last).toMatchObject({ value: 200, checks: 4, failures: 1, flagged: true, note: "4 checks, 1 failed" });
    expect(week[week.length - 2]).toMatchObject({ value: 50, checks: 1, flagged: false, note: "1 check, all passed" });
    expect(week[0]).toMatchObject({ value: null, checks: 0, note: "No checks" });
    const month = healthBuckets(records, 30, now);
    expect(month).toHaveLength(30);
    expect(month[month.length - 1]).toMatchObject({ checks: 5, failures: 1, value: 100 });
  });
});

describe("usage, quota and alerts", () => {
  it("describes used space against the quota", () => {
    expect(quotaUsage(null, null)).toEqual({ fraction: null, over: false, text: "Not measured yet" });
    expect(quotaUsage(512, null).text).toBe("512 B used · no quota");
    expect(quotaUsage(5 * 1024 ** 3, 10 * 1024 ** 3)).toEqual({ fraction: 0.5, over: false, text: "5.0 GB of 10.0 GB" });
    expect(quotaUsage(11 * 1024 ** 3, 10 * 1024 ** 3)).toMatchObject({ fraction: 1, over: true });
  });

  it("alerts for enabled unavailable locations, exceeded quotas and paused background work", () => {
    const base = { enabled: true, health: health({}), used_bytes: 10, quota_bytes: 100, background_restricted: false, restricted_reason: null };
    const alerts = storageAlerts(
      [
        { ...base, id: "a", name: "R2", health: health({ status: "unavailable", unavailable_since: "2026-11-30T11:00:00Z", error: "Timed out" }) },
        { ...base, id: "b", name: "B2", used_bytes: 150 },
        { ...base, id: "c", name: "Wasabi", background_restricted: true, restricted_reason: "Daily download limit reached" },
        { ...base, id: "d", name: "Off", enabled: false, health: health({ status: "unavailable" }) },
      ],
      NOW,
    );
    expect(alerts.map((a) => `${a.kind}:${a.location.id}`)).toEqual(["unavailable:a", "quota:b", "restricted:c"]);
    expect(alerts[0].message).toContain("R2 became unavailable 1 hour ago: Timed out");
    expect(alerts[0].message).toContain("Nothing is removed from the library.");
    expect(alerts[2].message).toContain("Daily download limit reached");
  });

  it("computes hit ratios and the latest stored size", () => {
    expect(hitRatio(3, 1)).toBe(0.75);
    expect(hitRatio(0, 0)).toBeNull();
    expect(formatPercent(0.756)).toBe("76%");
    expect(formatPercent(null)).toBe("—");
    expect(latestStored([{ stored_bytes: 5 }, { stored_bytes: 7 }, { stored_bytes: null }])).toBe(7);
    expect(latestStored([{ stored_bytes: null }])).toBeNull();
  });
});

describe("costs", () => {
  it("formats estimates with the currency, more digits for small amounts", () => {
    expect(formatCost(1.234, "USD")).toBe("$1.23");
    expect(formatCost(0.0042, "eur")).toBe("€0.0042");
    expect(formatCost(0.00001, "USD")).toBe("< $0.0001");
    expect(formatCost(12, null)).toBe("12.00");
    expect(formatCost(0, "USD")).toBe("$0.00");
    expect(formatCost(null, "USD")).toBe("—");
    expect(formatCost(2, "XYZ")).toMatch(/2\.00/);
  });
});

describe("connection tests", () => {
  const report = (over: Partial<TestReport>): TestReport => ({ ok: true, latency_ms: 840, steps: [], capabilities: {}, problems: [], warnings: [], ...over });

  it("summarizes a passing test", () => {
    const r = report({ steps: [{ key: "list", label: "List", ok: true, skipped: false, detail: null, duration_ms: 20 }, { key: "write", label: "Write", ok: false, skipped: true, detail: "Read-only", duration_ms: null }] });
    expect(testReportSummary(r)).toBe("All 1 check passed in 840 ms.");
    expect(stepStatus(r.steps[1])).toBe("skipped");
  });

  it("names the failed step and its specific message", () => {
    const r = report({
      ok: false,
      steps: [
        { key: "endpoint", label: "Reach the endpoint", ok: true, skipped: false, detail: null, duration_ms: 12 },
        { key: "list", label: "List the bucket", ok: false, skipped: false, detail: "The secret key is wrong (AccessDenied)", duration_ms: 230 },
      ],
    });
    expect(failedStep(r)?.key).toBe("list");
    expect(testReportSummary(r)).toBe("Failed at “List the bucket”: The secret key is wrong (AccessDenied)");
    expect(testReportSummary(report({ ok: false, problems: ["Bucket not found"] }))).toBe("The test failed: Bucket not found");
  });

  it("formats durations", () => {
    expect(formatDurationMs(840)).toBe("840 ms");
    expect(formatDurationMs(1234)).toBe("1.2 s");
    expect(formatDurationMs(12_345)).toBe("12 s");
    expect(formatDurationMs(null)).toBe("—");
  });
});

describe("deleting a location", () => {
  it("explains what still uses it", () => {
    const lines = referenceLines({ library_root: { id: "r", name: "Main" }, copies: 3, cache_entries: 1, rules: 0, jobs: 2 });
    expect(lines).toEqual([
      "It backs the library folder “Main”. Remove the folder from Library folders first (no files are deleted).",
      "3 copies of files are stored there. Remove the copies or move them first.",
      "1 cached file came from there. Evict them from the cache first.",
      "2 migration or replication jobs use it. Wait for them to finish or cancel them.",
    ]);
    expect(referenceLines({ vault_destinations: 1, vault_objects: 1200 })).toEqual([
      "1 Sonara Vault backup destination uses it. Remove them in Vault → Destinations first.",
      "1,200 Sonara Vault backup objects are stored there. Removing the destination with “Forget” frees the location; nothing stored there is deleted.",
    ]);
    expect(referenceLines(null)).toEqual([]);
  });
});

describe("direct playback check", () => {
  it("tells a CSP block, a load failure and a CORS problem apart", () => {
    expect(directCheckVerdict("ok", "ok")).toMatchObject({ ok: true });
    expect(directCheckVerdict("csp", null)).toMatchObject({ ok: false, csp: true, corsProblem: false });
    expect(directCheckVerdict("error", null)).toMatchObject({ ok: false, csp: false, corsProblem: false });
    expect(directCheckVerdict("timeout", null).text).toMatch(/15 seconds/);
    expect(directCheckVerdict("ok", "error")).toMatchObject({ ok: false, corsProblem: true });
  });

  it("builds the SONARA_CSP_MEDIA_ORIGINS value", () => {
    expect(cspMediaOriginsValue(["https://a.r2.cloudflarestorage.com", " https://s3.eu-west-1.amazonaws.com ", "https://a.r2.cloudflarestorage.com", ""])).toBe(
      "https://a.r2.cloudflarestorage.com https://s3.eu-west-1.amazonaws.com",
    );
  });

  it("reads the addresses typed for the bucket's CORS rule", () => {
    expect(parseWebOrigins(" https://Music.Example.com/, http://192.168.1.5:8080\nhttps://music.example.com:443 ")).toEqual({
      origins: ["https://music.example.com", "http://192.168.1.5:8080"],
      invalid: [],
    });
    expect(parseWebOrigins("music.example.com https://x.example.com/sonara ftp://x.example.com").invalid).toEqual([
      "music.example.com",
      "https://x.example.com/sonara",
      "ftp://x.example.com",
    ]);
    expect(corsOriginsError("https://music.example.com")).toBeNull();
    expect(corsOriginsError("   ")).toBe("Enter the address you open Sonara from.");
    expect(corsOriginsError("https://ok.example.com music.example.com")).toContain("“music.example.com”");
    expect(corsOriginsError(Array.from({ length: 11 }, (_, i) => `https://h${i}.example.com`).join(" "))).toBe("Up to 10 addresses.");
  });
});

describe("cache policies", () => {
  it("describes each policy in one sentence", () => {
    expect(describeCachePolicy({ kind: "frequent", target: null, params: { min_plays: 5, days: 30, limit: 200 }, location: null })).toBe("Up to 200 recordings played at least 5 times in the last 30 days.");
    expect(describeCachePolicy({ kind: "recent", target: null, params: { days: 7 }, location: { name: "R2" } })).toBe("Recordings played in the last 7 days, from R2.");
    expect(describeCachePolicy({ kind: "favorites", target: null, params: {}, location: null })).toBe("Liked songs.");
    expect(describeCachePolicy({ kind: "playlist", target: { name: "Road trip" }, params: {}, location: null })).toBe("Everything in “Road trip”.");
    expect(describeCachePolicy({ kind: "album", target: null, params: {}, location: null })).toBe("An album that no longer exists.");
  });
});

describe("library folders on storage", () => {
  it("shows a remote folder by its location, never its storage:// path", () => {
    const remote = { path: "storage://9b1c", storage: { location_id: "9b1c", kind: "s3" as const, flavor: "r2", location_name: "Music on R2", health_status: "healthy" as const, remote: true } };
    expect(isRemoteRoot(remote)).toBe(true);
    expect(rootPlace(remote)).toBe("Music on R2 (Cloudflare R2)");
    const local = { path: "/data/music", storage: { ...remote.storage, kind: "local" as const, flavor: "disk", remote: false } };
    expect(isRemoteRoot(local)).toBe(false);
    expect(rootPlace(local)).toBe("/data/music");
    expect(rootPlace({ path: "/data/music" })).toBe("/data/music");
  });
});

describe("small text helpers", () => {
  it("ends server messages with a full stop", () => {
    expect(asSentence("Connection refused")).toBe("Connection refused.");
    expect(asSentence("Timed out.")).toBe("Timed out.");
    expect(asSentence("")).toBe("");
  });

  it("doesn't repeat the provider type when it's the provider's name", () => {
    expect(providerLine({ name: "This server", kind: "local", flavor: "disk" })).toBe("This server");
    expect(providerLine({ name: "Cloudflare R2", kind: "s3", flavor: "r2" })).toBe("Cloudflare R2");
    expect(providerLine({ name: "Backblaze", kind: "s3", flavor: "b2" })).toBe("Backblaze · Backblaze B2");
  });

  it("says why a file is cached and names files without a track", () => {
    expect(cacheReasonLabel("played")).toBe("kept when played");
    expect(cacheReasonLabel("prefetch:favorites")).toBe("prefetched (favorites)");
    expect(cacheReasonLabel("prefetch:unknown")).toBe("prefetched");
    expect(cacheReasonLabel(null)).toBeNull();
    expect(cachedFileName({ asset_type: "album_artwork", track: null })).toBe("Album artwork");
    expect(cachedFileName({ asset_type: "audio", track: null })).toBe("A recording");
    expect(cachedFileName({ asset_type: "something_else", track: null })).toBe("Something else");
    expect(cachedFileName({ asset_type: "audio", track: { title: "Song" } })).toBe("Song");
  });
});
