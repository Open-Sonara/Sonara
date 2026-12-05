import { beforeEach, describe, expect, it, vi } from "vitest";
import { qualityKeys } from "./api";
import {
  ACTION_GROUPS,
  assetSummary,
  BLIND_OFF,
  blindReducer,
  blindTally,
  canLevelMatch,
  type CompareAsset,
  compareHref,
  compareTargetFrom,
  dbToGain,
  describeChange,
  describeQuality,
  experienceApi,
  experienceKeys,
  exportUrl,
  formatDb,
  HISTORY_ACTIONS,
  historyFilters,
  historyViewFrom,
  jobStatusText,
  levelGains,
  METRIC_KEYS,
  METRICS,
  overviewFiltersFrom,
  percent,
  switchPosition,
  unavailableNote,
} from "./experience";
import type { QualityFact } from "./types";

const calls: { method: string; path: string; body?: unknown }[] = [];
vi.mock("@/lib/api/client", () => {
  const record =
    (method: string) =>
    (path: string, body?: unknown) => {
      calls.push({ method, path, body: method === "get" ? undefined : body });
      return Promise.resolve({});
    };
  return { API_BASE: "/api/v1", api: { get: record("get"), post: record("post"), put: record("put"), patch: record("patch"), delete: record("delete") } };
});

beforeEach(() => {
  calls.length = 0;
});

const ID = "0193a2b4-0000-7000-8000-000000000001";
/** A fact of any type (`never` fits every `QualityFact<T>` field). */
const fact = (value: unknown, provenance: QualityFact<unknown>["provenance"] = "claimed") => ({ value, provenance, source: null, confidence: null }) as QualityFact<never>;

function asset(id: string, over: { gain?: number | null; lead?: number | null; duration?: number | null; codec?: string; lossless?: boolean } = {}): CompareAsset {
  return {
    audio_file_id: id,
    track_id: "t",
    status: "present",
    primary: false,
    preferred: false,
    playable: true,
    identity: { title: "Song", artists: ["Ada"], album: null, isrc: null, version_types: [], same_recording: true },
    mastering: { state: "unknown", basis: null, pinned: null },
    codec: { codec: fact(over.codec ?? "flac"), codec_profile: fact(null), container: fact("flac"), encoder: fact(null), lossless: fact(over.lossless ?? true), lossless_basis: null, verified_lossless: false },
    bitrate: { bitrate_kbps: fact(900), bitrate_mode: fact(null) },
    sample_rate: { sample_rate_hz: fact(44100) },
    bit_depth: { bit_depth: fact(16), effective_bit_depth: fact(null) },
    channel_layout: { channels: fact(2), channel_layout: fact(null) },
    duration: { duration_ms: fact(over.duration === undefined ? 200_000 : over.duration), leading_silence_ms: over.lead ?? null },
    size: { size_bytes: fact(1000) },
    provenance: { source: null, acquired_at: null, added_at: null, authenticity: fact(null), analysis_current: false },
    integrity: { available: false, status: "unknown", level: null, checked_at: null },
    loudness: { integrated_lufs: fact(null), loudness_range_lu: fact(null), true_peak_dbtp: fact(null), source: null, level_lufs: null, gain_db: over.gain === undefined ? null : over.gain, sources: [] },
    spectrogram: { available: false, cutoff_hz: fact(null), summary: null },
    tier: { available: false, reason: "not_built" },
    storage: { copies: [] },
  };
}

describe("the overview", () => {
  it("describes all eleven metrics", () => {
    expect(METRIC_KEYS).toHaveLength(11);
    for (const key of METRIC_KEYS) expect(METRICS[key].label.length).toBeGreaterThan(0);
    expect(METRICS.backup_bytes.unit).toBe("bytes");
    expect(METRICS.estimated_savings_bytes.help).toMatch(/estimate/i);
  });

  it("says why a metric has no number, never zero", () => {
    expect(unavailableNote({ reason: "not_built", feature: "analysis" })).toBe("Audio analysis isn’t available on this server yet.");
    expect(unavailableNote({ reason: "not_built", feature: "optimization" })).toBe("Storage optimization isn’t available on this server yet.");
    expect(unavailableNote({ reason: "not_computed", feature: "optimization" })).toBe("Not computed yet.");
    expect(percent(1, 4)).toBe("25 %");
    expect(percent(1, 0)).toBeNull();
    expect(percent(null, 4)).toBeNull();
  });

  it("reads its filters from the URL, leaving out unknown and empty ones", () => {
    const params = new URLSearchParams("codec=flac&artist_id=&nonsense=1&tier_kind=preferred");
    expect(overviewFiltersFrom(params)).toEqual({ codec: "flac", tier_kind: "preferred" });
  });

  it("calls the documented endpoints, with keys under the live-updated roots", async () => {
    await experienceApi.overview({ codec: "flac", album_id: ID });
    await experienceApi.history({ action: ["asset_replaced", "rollback_completed"], verified: true }, "c1", 25);
    await experienceApi.trackHistory(ID);
    await experienceApi.compare({ track: ID });
    await experienceApi.compare({ assets: ["a", "b"] });
    await experienceApi.setPreferred(ID, "a");
    expect(calls).toEqual([
      { method: "get", path: `/quality/overview?codec=flac&album_id=${ID}` },
      { method: "get", path: "/quality/history?action=asset_replaced&action=rollback_completed&verified=true&cursor=c1&limit=25" },
      { method: "get", path: `/tracks/${ID}/quality/history?limit=20` },
      { method: "get", path: `/quality/compare?track_id=${ID}` },
      { method: "get", path: "/quality/compare?audio_file_id=a&audio_file_id=b" },
      { method: "put", path: `/tracks/${ID}/preferred-audio-file`, body: { audio_file_id: "a" } },
    ]);
    expect(experienceKeys.overview({}).slice(0, 2)).toEqual([...qualityKeys.overview]);
    expect(experienceKeys.trackHistory(ID).slice(0, 3)).toEqual([...qualityKeys.track(ID)]);
    for (const key of [experienceKeys.history({}), experienceKeys.compare({ track: ID }), experienceKeys.spectrogram(ID)]) expect(key[0]).toBe("quality");
  });

  it("words a job's state", () => {
    expect(jobStatusText({ state: "waiting", waiting_for: "approval", progress: null, step: null })).toBe("Waiting for approval");
    expect(jobStatusText({ state: "running", waiting_for: null, progress: 0.4, step: "backing_up" })).toBe("Running · backing up · 40 %");
    expect(jobStatusText({ state: "queued", waiting_for: null, progress: null, step: null })).toBe("Queued");
  });
});

describe("history", () => {
  it("groups every action exactly once", () => {
    const grouped = ACTION_GROUPS.flatMap((g) => [...g.actions]);
    expect(new Set(grouped).size).toBe(grouped.length);
    expect(new Set(grouped)).toEqual(new Set(HISTORY_ACTIONS));
  });

  it("turns the page's URL into API filters", () => {
    const view = historyViewFrom(new URLSearchParams("group=backups&outcome=failed&verified=true&mine=true&from=2026-03-01&to=2026-03-31&track=t1&group2=x&outcome2=y"));
    expect(view).toEqual({ group: "backups", outcome: "failed", verified: true, mine: true, from: "2026-03-01", to: "2026-03-31", track: "t1" });
    const filters = historyFilters(view, "me");
    expect(filters.action).toEqual(ACTION_GROUPS.find((g) => g.key === "backups")?.actions);
    expect(filters).toMatchObject({ outcome: "failed", verified: true, actor_id: "me", track_id: "t1" });
    expect(new Date(filters.since!).getDate()).toBe(1);
    // the last day is included: until is the next midnight (exclusive)
    const until = new Date(filters.until!);
    expect([until.getMonth(), until.getDate(), until.getHours()]).toEqual([3, 1, 0]);
    expect(historyViewFrom(new URLSearchParams("group=nope&outcome=great&from=yesterday"))).toEqual({});
    expect(historyFilters({ mine: true }, null)).toEqual({});
  });

  it("describes quality before and after", () => {
    expect(describeQuality({ codec: "mp3", bitrate_kbps: 320, lossless: false })).toBe("MP3 320 kbps");
    expect(describeQuality({ codec: "flac", lossless: true, bit_depth: 24, sample_rate_hz: 96000, tier: { key: "hires", label: "Hi-Res" } })).toBe("FLAC 24-bit / 96 kHz (Hi-Res)");
    expect(describeQuality({ codec: "flac", lossless: true, sample_rate_hz: 44100, tier_key: "lossless" })).toBe("FLAC 44.1 kHz (lossless)");
    expect(describeQuality({})).toBeNull();
    expect(describeChange({ before: { codec: "mp3", bitrate_kbps: 320 }, after: { codec: "flac", lossless: true, bit_depth: 16, sample_rate_hz: 44100 } })).toBe("MP3 320 kbps → FLAC 16-bit / 44.1 kHz");
    expect(describeChange({ before: null, after: { codec: "opus", bitrate_kbps: 160 } })).toBe("OPUS 160 kbps");
    expect(describeChange({ before: null, after: null })).toBeNull();
  });

  it("builds export links with the same filters", () => {
    expect(exportUrl("csv")).toBe("/api/v1/quality/history/export?format=csv");
    expect(exportUrl("json", { action: ["asset_replaced"], track_id: "t1" })).toBe("/api/v1/quality/history/export?format=json&action=asset_replaced&track_id=t1");
  });
});

describe("level matching", () => {
  it("converts decibels to gain", () => {
    expect(dbToGain(0)).toBe(1);
    expect(dbToGain(-6)).toBeCloseTo(0.501, 3);
    expect(dbToGain(-20)).toBeCloseTo(0.1, 6);
  });

  it("turns every asset down to the quietest one, never up", () => {
    const assets = [asset("a", { gain: -4 }), asset("b", { gain: 0 }), asset("c", { gain: 1.5 })];
    const gains = levelGains(assets, true);
    expect(gains.a).toBeCloseTo(0.631, 3);
    expect(gains.b).toBe(1);
    expect(gains.c).toBe(1); // a positive gain from a bad payload is clamped: matching only ever turns down
    expect(levelGains(assets, false)).toEqual({ a: 1, b: 1, c: 1 });
    expect(levelGains([asset("a", { gain: null })], true)).toEqual({ a: 1 });
  });

  it("is possible only when every asset has a measurement of one kind", () => {
    expect(canLevelMatch({ level_match_lufs: -14, assets: [asset("a", { gain: -4 }), asset("b", { gain: 0 })] })).toBe(true);
    expect(canLevelMatch({ level_match_lufs: null, assets: [asset("a"), asset("b")] })).toBe(false);
    expect(canLevelMatch({ level_match_lufs: -14, assets: [asset("a", { gain: -4 }), asset("b")] })).toBe(false);
    expect(formatDb(-4.06)).toBe("−4.1 dB");
    expect(formatDb(0.01)).toBe("0 dB");
    expect(formatDb(2)).toBe("+2.0 dB");
  });

  it("switches at the same moment of the music, allowing for silence before it", () => {
    const early = asset("a", { lead: 0 });
    const late = asset("b", { lead: 1500 });
    expect(switchPosition(10, early, late)).toBe(11.5);
    expect(switchPosition(11.5, late, early)).toBe(10);
    expect(switchPosition(0.5, late, early)).toBe(0); // never before the start
    expect(switchPosition(500, early, asset("c", { duration: 200_000 }))).toBe(200); // never past the end
    expect(switchPosition(42, asset("x"), asset("y", { duration: null }))).toBe(42); // no silence known: same time
  });
});

describe("the blind test", () => {
  const pair: [string, string] = ["a", "b"];

  it("hides the pair as X and Y in a random order", () => {
    expect(blindReducer(BLIND_OFF, { type: "start", pair, random: 0.2 })).toMatchObject({ phase: "listening", x: "a", y: "b", choice: null, rounds: [] });
    expect(blindReducer(BLIND_OFF, { type: "start", pair, random: 0.7 })).toMatchObject({ x: "b", y: "a" });
    expect(blindReducer(BLIND_OFF, { type: "start", pair: ["a", "a"], random: 0.1 })).toBe(BLIND_OFF);
  });

  it("reveals only after a choice, then tallies rounds", () => {
    let s = blindReducer(BLIND_OFF, { type: "start", pair, random: 0.7 }); // X = b
    expect(blindReducer(s, { type: "reveal" })).toBe(s); // nothing chosen yet
    s = blindReducer(s, { type: "choose", choice: "X" });
    s = blindReducer(s, { type: "reveal" });
    expect(s.phase).toBe("revealed");
    expect(blindReducer(s, { type: "choose", choice: "Y" }).choice).toBe("X"); // no changing your answer after the reveal
    s = blindReducer(s, { type: "next", random: 0.1 }); // X = a
    expect(s).toMatchObject({ phase: "listening", x: "a", y: "b", choice: null });
    s = blindReducer(blindReducer(s, { type: "choose", choice: "X" }), { type: "reveal" });
    s = blindReducer(blindReducer(blindReducer(s, { type: "next", random: 0.9 }), { type: "choose", choice: "same" }), { type: "reveal" });
    expect(blindTally(s)).toEqual({ picks: { a: 1, b: 1 }, same: 1, rounds: 3 });
    expect(blindReducer(s, { type: "stop" })).toEqual(BLIND_OFF);
  });
});

describe("the comparison's address", () => {
  it("compares a recording's assets or chosen ones", () => {
    expect(compareTargetFrom(new URLSearchParams("track=t1"))).toEqual({ track: "t1" });
    expect(compareTargetFrom(new URLSearchParams("asset=a&asset=b&asset=a"))).toEqual({ assets: ["a", "b"] });
    expect(compareTargetFrom(new URLSearchParams("asset=a&track=t1"))).toEqual({ track: "t1" }); // one asset alone isn't a comparison
    expect(compareTargetFrom(new URLSearchParams(""))).toBeNull();
    expect(compareHref({ track: "t 1" })).toBe("/quality/compare?track=t%201");
    expect(compareHref({ assets: ["a", "b"] })).toBe("/quality/compare?asset=a&asset=b");
    expect(assetSummary(asset("a"))).toBe("FLAC 16-bit / 44.1 kHz");
    expect(assetSummary(asset("b", { codec: "mp3", lossless: false }))).toBe("MP3 900 kbps");
  });
});
