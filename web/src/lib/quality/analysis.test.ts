import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { availableParts } from "@/components/quality/track/quality-section";
import { Technical } from "@/components/quality/track/technical";
import { ApiError } from "@/lib/api/errors";
import {
  analysisApi,
  analysisKeys,
  AUTHENTICITY_LABELS,
  authenticityExplanation,
  canPan,
  canZoomIn,
  CHECK_RESULT_LABELS,
  CHECK_RESULTS,
  DECODE_LEVELS,
  DIAGNOSTIC_CODES,
  DIAGNOSTIC_LABELS,
  FAILURE_LABELS,
  fetchSpectrogram,
  formatBitDepth,
  formatBitrate,
  formatChannels,
  formatConfidence,
  formatHz,
  formatLevel,
  formatLine,
  formatSampleRate,
  INTEGRITY_FAILURES,
  INTEGRITY_STATUS_HELP,
  INTEGRITY_STATUS_LABELS,
  isWholeFile,
  jobStatusText,
  labelOf,
  LEVEL_HELP,
  LEVEL_LABELS,
  pan,
  QUEUE_REASON_LABELS,
  QUEUE_REASONS,
  SIGNAL_CODES,
  SIGNAL_LABELS,
  viewLabel,
  WHOLE_FILE,
  zoomIn,
  zoomOut,
} from "./analysis";
import { qualityKeys } from "./api";
import { BUILT } from "./built/analysis";
import { BUILT_PAGES, visibleSections } from "./nav";
import { staleKeys } from "./realtime";
import { AUTHENTICITY_VERDICTS, INTEGRITY_LEVELS, INTEGRITY_STATUSES, type QualityJob } from "./types";

const calls: { method: string; path: string; body?: unknown }[] = [];
vi.mock("@/lib/api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api/client")>();
  const record =
    (method: string) =>
    (path: string, bodyOrOptions?: unknown) => {
      calls.push({ method, path, body: method === "get" || method === "delete" ? undefined : bodyOrOptions });
      return Promise.resolve({});
    };
  return { ...actual, api: { get: record("get"), post: record("post"), put: record("put"), patch: record("patch"), delete: record("delete") } };
});

const ID = "0193a2b4-0000-7000-8000-000000000001";
const TRACK = "0193a2b4-0000-7000-8000-000000000002";

beforeEach(() => {
  calls.length = 0;
});

afterEach(() => {
  vi.unstubAllGlobals();
});

function job(overrides: Partial<QualityJob> = {}): QualityJob {
  return {
    id: ID,
    kind: "analyze",
    state: "running",
    step: null,
    waiting_for: null,
    track_id: TRACK,
    audio_file_id: ID,
    candidate_id: null,
    created_by_id: null,
    progress: null,
    params: {},
    result: {},
    error: null,
    attempts: 0,
    next_attempt_at: null,
    expires_at: null,
    created_at: "2026-12-01T00:00:00Z",
    started_at: null,
    finished_at: null,
    updated_at: "2026-12-01T00:00:00Z",
    ...overrides,
  };
}

describe("analysis client", () => {
  it("calls the documented endpoints", async () => {
    await analysisApi.technical(TRACK);
    await analysisApi.analysis(ID);
    await analysisApi.integrity(ID, 5);
    await analysisApi.analyze(TRACK);
    await analysisApi.analyze(TRACK, [ID]);
    await analysisApi.verify(TRACK, "full_decode", [ID]);
    await analysisApi.verifyLibrary("partial_decode");
    await analysisApi.setAuthenticity(ID, "no_indicators", "My own rip");
    await analysisApi.setAuthenticity(ID, null, null);
    await analysisApi.health();
    await analysisApi.queue({ cursor: "abc" });
    await analysisApi.suspected({ kind: "resolution", limit: 10 });
    await analysisApi.failures();
    expect(calls).toEqual([
      { method: "get", path: `/tracks/${TRACK}/quality/technical` },
      { method: "get", path: `/audio-files/${ID}/analysis` },
      { method: "get", path: `/audio-files/${ID}/integrity?limit=5` },
      { method: "post", path: `/tracks/${TRACK}/quality/analyze`, body: { audio_file_ids: [] } },
      { method: "post", path: `/tracks/${TRACK}/quality/analyze`, body: { audio_file_ids: [ID] } },
      { method: "post", path: `/tracks/${TRACK}/quality/verify`, body: { level: "full_decode", audio_file_ids: [ID] } },
      { method: "post", path: "/quality/verify", body: { level: "partial_decode", track_ids: [] } },
      { method: "put", path: `/audio-files/${ID}/authenticity`, body: { verdict: "no_indicators", note: "My own rip" } },
      { method: "put", path: `/audio-files/${ID}/authenticity`, body: { verdict: null, note: null } },
      { method: "get", path: "/quality/health" },
      { method: "get", path: "/quality/analysis/queue?cursor=abc" },
      { method: "get", path: "/quality/suspected-transcodes?kind=resolution&limit=10" },
      { method: "get", path: "/quality/integrity-failures" },
    ]);
  });

  it("keeps track data under the recording's key, so a finished job refreshes it, and spectrograms outside it", () => {
    const technical = analysisKeys.technical(TRACK);
    expect(technical.slice(0, 3)).toEqual([...qualityKeys.track(TRACK)]);
    const stale = staleKeys({ type: "quality.job_updated", payload: { job_id: ID, state: "completed", track_id: TRACK } });
    expect(stale).toContainEqual(qualityKeys.track(TRACK));
    const spectrogram = analysisKeys.spectrogram(ID, WHOLE_FILE, { width: 1200, height: 400 });
    expect(spectrogram.slice(0, 3)).not.toEqual([...qualityKeys.track(TRACK)]);
    for (const key of [technical, spectrogram, analysisKeys.health, analysisKeys.queue, analysisKeys.suspected("lossy_origin"), analysisKeys.failures]) {
      expect(key[0]).toBe(qualityKeys.all[0]);
    }
  });
});

describe("spectrogram fetch", () => {
  it("returns the image when it's rendered", async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response(new Blob([new Uint8Array([137, 80, 78, 71])], { type: "image/png" }), { status: 200, headers: { "Content-Type": "image/png" } }));
    vi.stubGlobal("fetch", fetchMock);
    const result = await fetchSpectrogram(ID, { start_ms: 1000, end_ms: 5000 }, { width: 1200, height: 400 });
    expect(result.kind).toBe("image");
    expect(String(fetchMock.mock.calls[0][0])).toBe(`/api/v1/audio-files/${ID}/spectrogram?start_ms=1000&end_ms=5000&width=1200&height=400`);
  });

  it("returns the rendering job on 202, without the segment for the whole file", async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response(JSON.stringify({ job: job({ kind: "spectrogram", state: "queued" }) }), { status: 202, headers: { "Content-Type": "application/json" } }));
    vi.stubGlobal("fetch", fetchMock);
    const result = await fetchSpectrogram(ID, WHOLE_FILE, { width: 1200, height: 400 });
    expect(result).toMatchObject({ kind: "job", job: { kind: "spectrogram", state: "queued" } });
    expect(String(fetchMock.mock.calls[0][0])).toBe(`/api/v1/audio-files/${ID}/spectrogram?width=1200&height=400`);
  });

  it("throws the server's error (FFmpeg missing) and a network error", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(new Response(JSON.stringify({ error: { code: "ffmpeg_missing", message: "FFmpeg isn't installed." } }), { status: 503, headers: { "Content-Type": "application/json" } })),
    );
    await expect(fetchSpectrogram(ID, WHOLE_FILE, { width: 1200, height: 400 })).rejects.toMatchObject({ code: "ffmpeg_missing", status: 503 });
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("Failed to fetch")));
    const error = await fetchSpectrogram(ID, WHOLE_FILE, { width: 1200, height: 400 }).catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ApiError);
    expect((error as ApiError).code).toBe("network_error");
  });
});

describe("labels", () => {
  it("labels every value of the server's vocabularies", () => {
    for (const v of AUTHENTICITY_VERDICTS) expect(AUTHENTICITY_LABELS[v]).toBeTruthy();
    for (const s of INTEGRITY_STATUSES) {
      expect(INTEGRITY_STATUS_LABELS[s]).toBeTruthy();
      expect(INTEGRITY_STATUS_HELP[s]).toBeTruthy();
    }
    for (const l of INTEGRITY_LEVELS) {
      expect(LEVEL_LABELS[l]).toBeTruthy();
      expect(LEVEL_HELP[l]).toBeTruthy();
    }
    for (const r of CHECK_RESULTS) expect(CHECK_RESULT_LABELS[r]).toBeTruthy();
    for (const f of INTEGRITY_FAILURES) expect(FAILURE_LABELS[f]).toBeTruthy();
    for (const d of DIAGNOSTIC_CODES) expect(DIAGNOSTIC_LABELS[d]).toBeTruthy();
    for (const c of SIGNAL_CODES) expect(SIGNAL_LABELS[c]).toBeTruthy();
    for (const q of QUEUE_REASONS) expect(QUEUE_REASON_LABELS[q]).toBeTruthy();
    expect(DECODE_LEVELS).not.toContain("checksum");
    expect(DECODE_LEVELS).not.toContain("metadata");
  });

  it("falls back to a readable value for something new", () => {
    expect(labelOf(FAILURE_LABELS, "truncated")).toBe("Truncated");
    expect(labelOf(FAILURE_LABELS, "brand_new_class")).toBe("brand new class");
    expect(labelOf(FAILURE_LABELS, null)).toBe("—");
  });

  it("says unavailable isn't damage", () => {
    expect(INTEGRITY_STATUS_HELP.unavailable).toMatch(/isn’t damage/);
    expect(INTEGRITY_STATUS_LABELS.unavailable).not.toMatch(/damage|corrupt/i);
  });

  it("spells out a verdict's uncertainty", () => {
    const likely = authenticityExplanation({ verdict: "likely_lossy_origin", confidence: 0.8, override: null });
    expect(likely).toContain("80%");
    expect(likely).toMatch(/estimate/);
    expect(likely).toMatch(/nothing is changed or replaced/);
    expect(authenticityExplanation({ verdict: "possible_lossy_origin", confidence: 0.45, override: null })).toMatch(/not enough to be sure/);
    expect(authenticityExplanation({ verdict: "no_indicators", confidence: 0.1, override: null })).toMatch(/doesn’t prove/);
    expect(authenticityExplanation({ verdict: "confirmed_by_source", confidence: null, override: null })).toMatch(/Only a person/);
    expect(authenticityExplanation({ verdict: "not_assessable", confidence: null, override: null })).toMatch(/enough to judge/);
    const override = { verdict: "no_indicators" as const, by_id: null, by_name: "Sam", at: null, note: null };
    expect(authenticityExplanation({ verdict: "no_indicators", confidence: 0.8, override })).toMatch(/Set by a person by Sam/);
    expect(authenticityExplanation(null)).toBe("Not analyzed yet.");
  });
});

describe("formatting", () => {
  it("formats technical values", () => {
    expect(formatSampleRate(44100)).toBe("44.1 kHz");
    expect(formatSampleRate(48000)).toBe("48 kHz");
    expect(formatSampleRate(null)).toBe("—");
    expect(formatHz(16000)).toBe("16.0 kHz");
    expect(formatHz(800)).toBe("800 Hz");
    expect(formatBitrate(320, "cbr")).toBe("320 kbps CBR");
    expect(formatBitrate(1411, "unknown")).toBe("1,411 kbps");
    expect(formatChannels(1)).toBe("Mono");
    expect(formatChannels(2, "stereo")).toBe("Stereo");
    expect(formatChannels(6, "5.1")).toBe("6 channels (5.1)");
    expect(formatLevel(-14.24, "LUFS")).toBe("−14.2 LUFS");
    expect(formatLevel(-0.01, "dBTP")).toBe("0.0 dBTP");
    expect(formatLevel(null, "LU")).toBe("—");
    expect(formatBitDepth(24, 16)).toBe("24-bit (16 used)");
    expect(formatBitDepth(16, 16)).toBe("16-bit");
    expect(formatBitDepth(null)).toBe("—");
    expect(formatConfidence(0.804)).toBe("80%");
    expect(formatLine({ codec: "flac", sample_rate_hz: 44100, bit_depth: 16, bitrate_kbps: 900 })).toBe("FLAC · 44.1 kHz · 16-bit");
    expect(formatLine({ codec: "mp3", sample_rate_hz: null, bit_depth: null, bitrate_kbps: 320 })).toBe("MP3 · 320 kbps");
  });

  it("describes a running job, and waiting for storage plainly", () => {
    expect(jobStatusText(job({ progress: 0.4 }))).toBe("Analyzing… 40%");
    expect(jobStatusText(job({ kind: "verify", state: "queued" }))).toBe("Verifying: queued");
    expect(jobStatusText(job({ state: "waiting", waiting_for: "storage" }))).toMatch(/storage isn’t reachable/);
    expect(jobStatusText(job({ state: "failed", error: "FFmpeg isn't installed" }))).toBe("Analyzing failed: FFmpeg isn't installed");
  });
});

describe("spectrogram zoom", () => {
  const D = 240_000;

  it("zooms around the middle, at least a second, and back out to the whole file", () => {
    const half = zoomIn(WHOLE_FILE, D);
    expect(half).toEqual({ start_ms: 60_000, end_ms: 180_000 });
    let view = half;
    for (let i = 0; i < 20; i++) view = zoomIn(view, D);
    expect(view.end_ms! - view.start_ms!).toBe(1000);
    expect(canZoomIn(view, D)).toBe(false);
    expect(zoomOut(half, D)).toEqual(WHOLE_FILE);
    expect(isWholeFile(zoomOut(WHOLE_FILE, D))).toBe(true);
    expect(canZoomIn(WHOLE_FILE, 1500)).toBe(false);
  });

  it("pans by half a view without leaving the file", () => {
    const view = { start_ms: 0, end_ms: 60_000 };
    expect(canPan(view, D, -1)).toBe(false);
    expect(pan(view, D, 1)).toEqual({ start_ms: 30_000, end_ms: 90_000 });
    expect(pan({ start_ms: 200_000, end_ms: 230_000 }, D, 1)).toEqual({ start_ms: 210_000, end_ms: 240_000 });
    expect(canPan({ start_ms: 210_000, end_ms: 240_000 }, D, 1)).toBe(false);
    expect(pan(WHOLE_FILE, D, 1)).toEqual(WHOLE_FILE);
  });

  it("names the range", () => {
    expect(viewLabel(WHOLE_FILE, D)).toBe("Whole file, 0:00–4:00");
    expect(viewLabel({ start_ms: 60_000, end_ms: 90_000 }, D)).toBe("1:00–1:30");
  });
});

describe("QA's pages and track part", () => {
  it("lists Audio health, Suspected transcodes, Corrupted recordings and the Analysis queue", () => {
    expect([...BUILT].sort()).toEqual(["analysis-queue", "audio-health", "corrupted", "suspected-transcodes"]);
    for (const key of BUILT) expect(BUILT_PAGES.has(key)).toBe(true);
    const listed = visibleSections({ permissions: ["quality.use"] }).map((s) => s.key);
    expect(listed.filter((k) => BUILT.includes(k))).toEqual(["audio-health", "suspected-transcodes", "corrupted", "analysis-queue"]);
    expect(visibleSections({ permissions: ["library.view"] })).toEqual([]);
  });

  it("makes the technical part available on the track page", () => {
    expect(Technical.available).toBe(true);
    expect(Technical.heading).toBe("Technical quality");
    expect(availableParts().map((p) => p.heading)).toContain("Technical quality");
  });
});
