import { beforeEach, describe, expect, it, vi } from "vitest";
import { qualityKeys } from "./api";
import { staleKeys } from "./realtime";
import { claimsSummary, compareHref, isOpen, masteringLabel, providerName, stoppedLabel, upgradeKeys, upgradesApi } from "./upgrades";

const calls: { method: string; path: string; body?: unknown }[] = [];
vi.mock("@/lib/api/client", () => {
  const record =
    (method: string) =>
    (path: string, body?: unknown) => {
      calls.push({ method, path, body: method === "get" || method === "delete" ? undefined : body });
      return Promise.resolve({});
    };
  return { api: { get: record("get"), post: record("post"), put: record("put"), patch: record("patch"), delete: record("delete") } };
});

beforeEach(() => {
  calls.length = 0;
});

const ID = "0193a2b4-0000-7000-8000-000000000001";
const T = "0193a2b4-0000-7000-8000-0000000000aa";

describe("upgrades client", () => {
  it("calls the documented endpoints", async () => {
    await upgradesApi.list({ state: "found", limit: 50, cursor: null });
    await upgradesApi.get(ID);
    await upgradesApi.approve(ID);
    await upgradesApi.reject(ID, { permanently: true, reason: "Not this one" });
    await upgradesApi.reviews({ reason: "mastering_different" });
    await upgradesApi.decide(ID, { decision: "keep_both" });
    await upgradesApi.watchlist({ status: "active" });
    await upgradesApi.fallbacks();
    await upgradesApi.budget();
    await upgradesApi.trackCandidates(T, { open_only: false });
    await upgradesApi.track(T);
    await upgradesApi.search(T);
    await upgradesApi.request(T);
    await upgradesApi.monitor(T, "auto");
    await upgradesApi.unmonitor(T);
    await upgradesApi.pinMastering(T, "current");
    expect(calls).toEqual([
      { method: "get", path: "/quality/upgrades?state=found&limit=50" },
      { method: "get", path: `/quality/upgrades/${ID}` },
      { method: "post", path: `/quality/upgrades/${ID}/approve`, body: undefined },
      { method: "post", path: `/quality/upgrades/${ID}/reject`, body: { permanently: true, reason: "Not this one" } },
      { method: "get", path: "/quality/reviews?reason=mastering_different" },
      { method: "post", path: `/quality/reviews/${ID}`, body: { decision: "keep_both" } },
      { method: "get", path: "/quality/watchlist?status=active" },
      { method: "get", path: "/quality/fallbacks" },
      { method: "get", path: "/quality/monitoring/budget" },
      { method: "get", path: `/tracks/${T}/quality/candidates?open_only=false` },
      { method: "get", path: `/tracks/${T}/quality/upgrades` },
      { method: "post", path: `/tracks/${T}/quality/search-upgrades`, body: undefined },
      { method: "post", path: `/tracks/${T}/quality/request-upgrade`, body: {} },
      { method: "put", path: `/tracks/${T}/quality/monitor`, body: { mode: "auto" } },
      { method: "delete", path: `/tracks/${T}/quality/monitor` },
      { method: "put", path: `/tracks/${T}/quality/pinned-mastering`, body: { mastering: "current" } },
    ]);
  });

  it("keeps its queries under the roots quality events refresh", () => {
    const covered = (event: string, payload: Record<string, unknown>, key: readonly unknown[]) =>
      staleKeys({ type: event, payload }).some((stale) => stale.every((part, i) => JSON.stringify(part) === JSON.stringify(key[i])));
    expect(covered("quality.candidates_changed", { track_ids: [T] }, upgradeKeys.list({ state: "found" }))).toBe(true);
    expect(covered("quality.candidates_changed", { track_ids: [T] }, upgradeKeys.watchlist({ status: "active" }))).toBe(true);
    expect(covered("quality.candidates_changed", { track_ids: [T] }, upgradeKeys.trackCandidates(T))).toBe(true);
    expect(covered("quality.review_changed", { count: 1 }, upgradeKeys.reviews({}))).toBe(true);
    expect(covered("quality.status_changed", { track_ids: [T] }, upgradeKeys.track(T))).toBe(true);
    expect(covered("quality.status_changed", { track_ids: [T] }, upgradeKeys.fallbacks)).toBe(true);
    for (const key of [upgradeKeys.budget, upgradeKeys.fallbacks, upgradeKeys.track(T)]) expect(key[0]).toBe(qualityKeys.all[0]);
  });
});

describe("upgrade labels", () => {
  it("summarizes what a source claims", () => {
    expect(claimsSummary({ codec: "flac", lossless: true, bit_depth: 24, sample_rate_hz: 96000, bitrate_kbps: 2800 })).toBe("FLAC · 24-bit · 96 kHz");
    expect(claimsSummary({ codec: "opus", bitrate_kbps: 160, sample_rate_hz: 48000 })).toBe("Opus · 48 kHz · 160 kbps");
    expect(claimsSummary({ codec: "mp3", bitrate_kbps: 320, sample_rate_hz: 44100 })).toBe("MP3 · 44.1 kHz · 320 kbps");
    expect(claimsSummary({ provider: "youtube" })).toBeNull();
    expect(claimsSummary(null)).toBeNull();
  });

  it("names providers, masterings and why a watch ended", () => {
    expect(providerName("internet_archive")).toBe("Internet Archive");
    expect(providerName("some_module")).toBe("some module");
    expect(providerName(null)).toBeNull();
    expect(masteringLabel({ mastering: "different" })).toBe("Another mastering");
    expect(masteringLabel({ mastering: "unknown" })).toBe("Mastering not compared yet");
    expect(masteringLabel(undefined)).toBe("Mastering not compared yet");
    expect(stoppedLabel("max_attempts")).toBe("Searched as often as allowed");
    expect(stoppedLabel("profile_monitoring_off")).toBe("Its quality profile no longer looks for upgrades");
    expect(stoppedLabel("profile_never")).toBe("Its quality profile never looks for upgrades");
    expect(stoppedLabel("acceptable_reached")).toMatch(/^An acceptable quality was reached/);
    expect(stoppedLabel(null)).toBeNull();
    expect(isOpen({ state: "review" })).toBe(true);
    expect(isOpen({ state: "excluded" })).toBe(false);
  });

  it("links a file candidate to the side-by-side comparison with the current file", () => {
    const track = { id: T, title: "Night Drive", artist: null, primary_audio_file_id: "cur" };
    expect(compareHref({ audio_file_id: "other", track })).toBe("/quality/compare?audio_file_id=cur&audio_file_id=other");
    expect(compareHref({ audio_file_id: null, track })).toBeNull();
    expect(compareHref({ audio_file_id: "cur", track })).toBeNull();
    expect(compareHref({ audio_file_id: "other", track: null })).toBeNull();
  });
});
