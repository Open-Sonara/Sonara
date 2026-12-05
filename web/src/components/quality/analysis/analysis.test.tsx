import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { Technical } from "@/components/quality/track/technical";
import type { Analysis, Health, SuspectedPage as SuspectedPageData, Technical as TechnicalData, TechnicalFact } from "@/lib/quality/analysis";
import type { QualityJob } from "@/lib/quality/types";
import { HealthPage } from "./health-page";
import { SuspectedPage } from "./suspected-page";

let permissions = ["quality.use"];
let responses: Record<string, unknown> = {};
const get = vi.fn((path: string) => {
  const key = Object.keys(responses).find((k) => path === k || path.startsWith(`${k}?`));
  return key ? Promise.resolve(responses[key]) : Promise.reject(new Error(`unexpected GET ${path}`));
});
const post = vi.fn((path: string, body?: unknown) => Promise.resolve({ job: job({ state: "queued" }), path, body }));
const put = vi.fn();

vi.mock("next/navigation", () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn() }),
  useSearchParams: () => new URLSearchParams(),
  usePathname: () => "/quality/suspected-transcodes",
}));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions }) }));
vi.mock("@/lib/api/client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api/client")>();
  return {
    ...actual,
    api: { get: (p: string) => get(p), post: (p: string, b?: unknown) => post(p, b), put: (...a: unknown[]) => put(...a), patch: vi.fn(), delete: vi.fn() },
  };
});

beforeAll(() => {
  Element.prototype.hasPointerCapture ??= () => false;
  Element.prototype.releasePointerCapture ??= () => undefined;
  Element.prototype.scrollIntoView ??= () => undefined;
});

const TRACK = "0193a2b4-0000-7000-8000-0000000000t1";
const FILE = "0193a2b4-0000-7000-8000-0000000000f1";
const JOB = "0193a2b4-0000-7000-8000-0000000000j1";

function job(overrides: Partial<QualityJob> = {}): QualityJob {
  return {
    id: JOB,
    kind: "spectrogram",
    state: "queued",
    step: null,
    waiting_for: null,
    track_id: TRACK,
    audio_file_id: FILE,
    candidate_id: null,
    created_by_id: "me",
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

const fact = <T,>(value: T | null, provenance: TechnicalFact<T>["provenance"] = value == null ? "unknown" : "claimed"): TechnicalFact<T> => ({ value, provenance });

function analysis(overrides: Partial<Analysis> = {}): Analysis {
  return {
    audio_file_id: FILE,
    track_id: TRACK,
    current_algorithm_version: 1,
    status: "ok",
    current: true,
    error: null,
    algorithm_version: 1,
    analyzed_at: "2026-12-01T00:00:00Z",
    elapsed_ms: 900,
    measured: { duration_ms: 240_000, integrated_lufs: -14.24, loudness_range_lu: 6.1, true_peak_dbtp: -0.8, sample_peak_dbfs: -1.0 },
    spectral: { cutoff_hz: 16000, summary: { text: "Content stops sharply at about 16.0 kHz, well below the top of the range (22.1 kHz).", shape: "sharp", cutoff_hz: 16000 } },
    claims: {},
    diagnostics: [
      { code: "unexpected_mono", severity: "advisory", confidence: 0.9, value: null, message: "Both channels carry the same audio." },
      { code: "clipping", severity: "error", confidence: 0.95, value: 812, message: "812 samples are clipped in 40 runs." },
    ],
    authenticity: {
      verdict: "likely_lossy_origin",
      analysis_verdict: "likely_lossy_origin",
      confidence: 0.8,
      signals: [
        { code: "lossy_cutoff", value: 16000, weight: 0.8, message: "The content stops sharply at 16.0 kHz (a drop of 42 dB within 1 kHz)." },
        { code: "limited_bandwidth", value: null, weight: 0, message: "Reported only." },
      ],
      override: null,
    },
    ...overrides,
  };
}

function technical(overrides: Partial<TechnicalData> = {}): TechnicalData {
  return {
    track_id: TRACK,
    title: "Song",
    ffmpeg: true,
    can_manage: false,
    files: [
      {
        audio_file_id: FILE,
        primary: true,
        status: "present",
        codec: "flac",
        container: "flac",
        facts: {
          codec: fact("flac"),
          codec_profile: fact<string>(null),
          container: fact("flac"),
          bitrate_kbps: fact(912, "estimated"),
          bitrate_mode: fact<string>(null),
          sample_rate_hz: fact(44100, "measured"),
          bit_depth: fact(24, "claimed"),
          effective_bit_depth: fact(16, "measured"),
          channels: fact(2, "measured"),
          channel_layout: fact("stereo"),
          duration_ms: fact(240_000, "measured"),
          size_bytes: fact(27_000_000),
          encoder: fact("reference libFLAC 1.4.3"),
          lossless: fact(true, "measured"),
          lossless_basis: "decoded",
          provenance_source: null,
        },
        analysis: analysis(),
        integrity: { status: "unavailable", level: "full_decode", checked_at: "2026-12-01T00:00:00Z", latest: null },
      },
    ],
    ...overrides,
  };
}

function wrap(node: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{node}</QueryClientProvider>);
}

beforeEach(() => {
  permissions = ["quality.use"];
  responses = { [`/tracks/${TRACK}/quality/technical`]: technical(), "/quality/jobs": { items: [], next_cursor: null } };
  get.mockClear();
  post.mockClear();
  put.mockClear();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

const TechnicalPart = Technical.Component;

describe("the track's technical part", () => {
  it("shows facts with their provenance, integrity, authenticity with its uncertainty, loudness and diagnostics", async () => {
    wrap(<TechnicalPart trackId={TRACK} title="Song" />);
    const facts = await screen.findByTestId("technical-facts");
    expect(within(facts).getByTestId("fact-sample-rate")).toHaveTextContent("44.1 kHz (measured)");
    expect(facts).toHaveTextContent("24-bit (16 used) (measured)");
    expect(facts).toHaveTextContent("912 kbps (estimated)");
    expect(facts).toHaveTextContent("Yes, confirmed by decoding");
    const integrity = screen.getByTestId("technical-integrity");
    expect(integrity).toHaveTextContent("Couldn’t be read");
    expect(integrity).toHaveTextContent("isn’t damage");
    const auth = screen.getByTestId("technical-authenticity");
    expect(auth).toHaveTextContent("Strong transcoding indicators · 80%");
    expect(auth).toHaveTextContent("This is an estimate");
    expect(auth).toHaveTextContent("reported, weighs nothing");
    expect(screen.queryByRole("button", { name: "Set verdict" })).toBeNull();
    expect(screen.getByTestId("technical-loudness")).toHaveTextContent("−14.2 LUFS");
    const diagnostics = screen.getByTestId("technical-diagnostics");
    expect(diagnostics.textContent?.indexOf("Technical error")).toBeLessThan(diagnostics.textContent?.indexOf("Observation") ?? 0);
    expect(screen.getByTestId("spectrum-summary")).toHaveTextContent("stops sharply at about 16.0 kHz");
  });

  it("starts an analysis and a verification of the file", async () => {
    const user = userEvent.setup();
    wrap(<TechnicalPart trackId={TRACK} title="Song" />);
    await user.click(await screen.findByRole("button", { name: /Analyze again/ }));
    await waitFor(() => expect(post).toHaveBeenCalledWith(`/tracks/${TRACK}/quality/analyze`, { audio_file_ids: [FILE] }));
    await user.click(screen.getByRole("button", { name: /Verify integrity/ }));
    await user.click(await screen.findByRole("menuitem", { name: /Full decode \(recommended\)/ }));
    await waitFor(() => expect(post).toHaveBeenCalledWith(`/tracks/${TRACK}/quality/verify`, { level: "full_decode", audio_file_ids: [FILE] }));
  });

  it("says FFmpeg is missing and offers only checks that don't decode", async () => {
    const user = userEvent.setup();
    responses[`/tracks/${TRACK}/quality/technical`] = technical({ ffmpeg: false });
    wrap(<TechnicalPart trackId={TRACK} title="Song" />);
    expect(await screen.findByTestId("ffmpeg-missing")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Analyze again/ })).toBeDisabled();
    expect(screen.queryByRole("button", { name: /Show spectrogram/ })).toBeNull();
    await user.click(screen.getByRole("button", { name: /Verify integrity/ }));
    const items = (await screen.findAllByRole("menuitem")).map((i) => i.textContent);
    expect(items.some((t) => t?.startsWith("Headers"))).toBe(true);
    expect(items.some((t) => t?.startsWith("Checksum"))).toBe(true);
    expect(items.some((t) => t?.startsWith("Full decode"))).toBe(false);
  });

  it("lets a manager record a verdict as evidence", async () => {
    const user = userEvent.setup();
    responses[`/tracks/${TRACK}/quality/technical`] = technical({ can_manage: true });
    put.mockResolvedValue(analysis());
    wrap(<TechnicalPart trackId={TRACK} title="Song" />);
    await user.click(await screen.findByRole("button", { name: "Set verdict" }));
    const dialog = await screen.findByTestId("verdict-dialog");
    expect(dialog).toHaveTextContent("recorded in history as evidence");
    await user.type(within(dialog).getByRole("textbox"), "Ripped from my CD");
    await user.click(within(dialog).getByRole("button", { name: "Save verdict" }));
    await waitFor(() => expect(put).toHaveBeenCalledWith(`/audio-files/${FILE}/authenticity`, { verdict: "likely_lossy_origin", note: "Ripped from my CD" }));
  });

  it("draws the spectrogram through a job, then shows it with its summary in words, and zooms", async () => {
    const user = userEvent.setup();
    const png = () => new Response(new Blob([new Uint8Array([137, 80, 78, 71])], { type: "image/png" }), { status: 200, headers: { "Content-Type": "image/png" } });
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(new Response(JSON.stringify({ job: job() }), { status: 202, headers: { "Content-Type": "application/json" } }))
      .mockResolvedValueOnce(png())
      .mockResolvedValueOnce(new Response(JSON.stringify({ job: job({ id: "j2" }) }), { status: 202, headers: { "Content-Type": "application/json" } }));
    vi.stubGlobal("fetch", fetchMock);
    responses[`/quality/jobs/${JOB}`] = job({ state: "completed", result: { key: "k", ready: true } });
    wrap(<TechnicalPart trackId={TRACK} title="Song" />);
    await user.click(await screen.findByRole("button", { name: /Show spectrogram/ }));
    const image = await screen.findByTestId("spectrogram-image");
    expect(image.getAttribute("alt")).toMatch(/^Spectrogram of Song, Whole file, 0:00–4:00\..*stops sharply at about 16\.0 kHz/);
    expect(screen.getByTestId("spectrogram-summary")).toHaveTextContent("In words:");
    expect(fetchMock).toHaveBeenCalledTimes(2);
    await user.click(screen.getByRole("button", { name: /Zoom in/ }));
    expect(screen.getByTestId("spectrogram-range")).toHaveTextContent("Showing 1:00–3:00");
    await screen.findByTestId("spectrogram-pending");
    expect(String(fetchMock.mock.calls[2][0])).toContain("start_ms=60000&end_ms=180000");
  });
});

function health(overrides: Partial<Health> = {}): Health {
  return {
    files: 12,
    present: 11,
    missing: 1,
    unreadable: 0,
    integrity: { ok: 6, warnings: 1, failed: 2, unavailable: 1, unknown: 1 },
    analysis: { current: 8, stale: 1, failed: 0, deferred: 1, never: 1 },
    authenticity: { no_indicators: 6, possible_lossy_origin: 1, likely_lossy_origin: 1, confirmed_by_source: 0, not_assessable: 0, inflated_resolution: 1 },
    diagnostic_errors: 1,
    recent_failures: [],
    recent_unavailable: [],
    skipped_formats: [{ library_root_id: "r1", library_name: "Music", extension: ".tak", count: 3 }],
    scans: { analysis_enabled: false, verification_enabled: false, window_start: "01:00", window_end: "06:00", timezone: "UTC", library_scan_level: "partial_decode", acquisition_level: "container" },
    ffmpeg: true,
    active_jobs: 0,
    algorithm_version: 1,
    ...overrides,
  };
}

describe("Audio health", () => {
  it("keeps files that couldn't be read apart from damaged ones, and lists skipped formats", async () => {
    responses["/quality/health"] = health();
    wrap(<HealthPage />);
    expect(await screen.findByTestId("health-damaged")).toHaveTextContent("2");
    expect(screen.getByTestId("health-unavailable")).toHaveTextContent("Couldn’t be read1");
    expect(screen.getByRole("link", { name: "Show damaged" })).toHaveAttribute("href", "/quality/corrupted");
    expect(screen.getByTestId("health-suspected")).toHaveTextContent("2");
    expect(screen.getByTestId("health-skipped-formats")).toHaveTextContent(".tak3 files in Music");
    expect(screen.getByTestId("health-scans")).toHaveTextContent("Scheduled analysisOff");
    expect(screen.queryByRole("button", { name: /Verify library/ })).toBeNull();
  });

  it("offers managers a library verification, without decoding depths when FFmpeg is missing", async () => {
    const user = userEvent.setup();
    permissions = ["quality.use", "quality.manage"];
    responses["/quality/health"] = health({ ffmpeg: false });
    wrap(<HealthPage />);
    expect(await screen.findByTestId("ffmpeg-missing")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /Verify library/ }));
    const dialog = await screen.findByTestId("verify-library-dialog");
    await user.click(within(dialog).getByRole("button", { name: "Start verification" }));
    await waitFor(() => expect(post).toHaveBeenCalledWith("/quality/verify", { level: "checksum", track_ids: [] }));
  });
});

describe("Suspected transcodes", () => {
  it("lists each file with its confidence, the uncertainty and its signals", async () => {
    const page: SuspectedPageData = {
      items: [
        {
          audio_file_id: FILE,
          track_id: TRACK,
          title: "Song",
          artist: "Artist",
          codec: "flac",
          container: "flac",
          sample_rate_hz: 44100,
          bit_depth: 16,
          bitrate_kbps: 900,
          primary: true,
          file_status: "present",
          authenticity: analysis().authenticity,
          analyzed_at: "2026-12-01T00:00:00Z",
          effective_bit_depth: 16,
          cutoff_hz: 16000,
          current: false,
        },
      ],
      next_cursor: null,
    };
    responses["/quality/suspected-transcodes"] = page;
    wrap(<SuspectedPage />);
    const row = await screen.findByTestId("suspected-row");
    expect(row).toHaveTextContent("Strong transcoding indicators · 80%");
    expect(row).toHaveTextContent("mastering filters and older recordings can look the same");
    expect(row).toHaveTextContent("Lossy-style cutoff (weight 80%)");
    expect(row).toHaveTextContent("Older analysis");
    expect(row).toHaveTextContent("16.0 kHz");
    expect(within(row).getByRole("link", { name: "Song" })).toHaveAttribute("href", `/tracks/${TRACK}`);
    expect(get).toHaveBeenCalledWith("/quality/suspected-transcodes?kind=lossy_origin");
  });
});
