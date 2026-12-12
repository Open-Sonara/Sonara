import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, renderHook, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { QualitySection } from "@/components/quality/track/quality-section";
import type { CompareAsset, Comparison, HistoryEntry, Metric, MetricKey, QualityOverview } from "@/lib/quality/experience";
import { METRIC_KEYS } from "@/lib/quality/experience";
import type { QualityFact } from "@/lib/quality/types";
import { QualityHome } from "../quality-home";
import { ComparePlayer, useCompareAudio } from "./compare-player";
import { CompareTable } from "./compare-table";
import { CompareBody } from "./compare-view";
import { HistoryView } from "./history-view";

const replace = vi.fn();
let search = new URLSearchParams();
let permissions = ["quality.use", "library.view", "library.stream"];
const api = { overview: vi.fn(), history: vi.fn(), trackHistory: vi.fn(), compare: vi.fn(), setPreferred: vi.fn(), jobs: vi.fn() };

vi.mock("next/navigation", () => ({ useRouter: () => ({ push: vi.fn(), replace }), usePathname: () => "/quality", useSearchParams: () => search }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn() } }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", display_name: "Me", permissions }), useAuth: () => ({ user: { id: "me", permissions } }) }));
vi.mock("@/lib/quality/api", async (original) => {
  const actual = await original<typeof import("@/lib/quality/api")>();
  return { ...actual, qualityJobsApi: { ...actual.qualityJobsApi, list: (params: unknown) => api.jobs(params) } };
});
vi.mock("@/lib/quality/experience", async (original) => {
  const actual = await original<typeof import("@/lib/quality/experience")>();
  return {
    ...actual,
    experienceApi: {
      overview: (f: unknown) => api.overview(f),
      history: (f: unknown, c: unknown, l: unknown) => api.history(f, c, l),
      trackHistory: (id: string, c: unknown, l: unknown) => api.trackHistory(id, c, l),
      compare: (t: unknown) => api.compare(t),
      setPreferred: (t: string, a: string | null) => api.setPreferred(t, a),
    },
  };
});

/** A fact of any type (`never` fits every `QualityFact<T>` field). */
const fact = (value: unknown, provenance: QualityFact<unknown>["provenance"] = "claimed") => ({ value, provenance, source: null, confidence: null }) as QualityFact<never>;

function asset(id: string, over: Omit<Partial<CompareAsset>, "codec"> & { codec?: string; lossless?: boolean; gain?: number | null } = {}): CompareAsset {
  const { codec = "flac", lossless = true, gain = null, ...rest } = over;
  return {
    audio_file_id: id,
    track_id: "t1",
    status: "present",
    primary: false,
    preferred: false,
    playable: true,
    identity: { title: "Song", artists: ["Ada"], album: "First", isrc: null, version_types: [], same_recording: true },
    mastering: { state: "unknown", basis: null, pinned: null },
    codec: { codec: fact(codec), codec_profile: fact(null), container: fact(codec), encoder: fact(null), lossless: fact(lossless), lossless_basis: null, verified_lossless: false },
    bitrate: { bitrate_kbps: fact(lossless ? 900 : 320), bitrate_mode: fact(null) },
    sample_rate: { sample_rate_hz: fact(44100) },
    bit_depth: { bit_depth: fact(lossless ? 16 : null), effective_bit_depth: fact(null) },
    channel_layout: { channels: fact(2), channel_layout: fact(null) },
    duration: { duration_ms: fact(200_000), leading_silence_ms: null },
    size: { size_bytes: fact(8_000_000, "measured") },
    provenance: { source: null, acquired_at: null, added_at: "2026-01-01T00:00:00Z", authenticity: fact(null), analysis_current: false },
    integrity: { available: false, status: "unknown", level: null, checked_at: null },
    loudness: { integrated_lufs: fact(null), loudness_range_lu: fact(null), true_peak_dbtp: fact(null), source: null, level_lufs: null, gain_db: gain, sources: [] },
    spectrogram: { available: false, cutoff_hz: fact(null), summary: null },
    tier: { available: false, reason: "not_built" },
    storage: { copies: [{ kind: "library", state: "present", protected: false, provider_kind: "local", health: "healthy", playback_allowed: true }] },
    ...rest,
  };
}

function comparison(over: Partial<Comparison> = {}): Comparison {
  const assets = over.assets ?? [asset("a", { primary: true, gain: -4 }), asset("b", { codec: "mp3", lossless: false, gain: 0 })];
  return {
    assets,
    reference_audio_file_id: assets[0].audio_file_id,
    same_recording: true,
    track_ids: ["t1"],
    level_match_lufs: -14,
    level_match_source: "quality_analysis",
    playback: { available: true, reason: null },
    preference: { available: false, allowed: false },
    parts: {} as Comparison["parts"],
    ...over,
  };
}

function overview(available: boolean): QualityOverview {
  const metrics = Object.fromEntries(
    METRIC_KEYS.map((k): [MetricKey, Metric] => [k, available ? { available: true, value: 3, total: 10 } : { available: false, value: null, reason: "not_built", feature: k === "integrity_failures" ? "integrity" : "analysis" }]),
  ) as Record<MetricKey, Metric>;
  if (available) metrics.active_upgrades = { available: true, value: 2, waiting_for_approval: 1, scope: "yours" };
  return {
    metrics,
    filters: {},
    parts: { analysis: available, integrity: available, spectrogram: false, profiles: available, evaluator: false, upgrades: false, lifecycle: available, backups: false, preference: false, optimization: false, streaming: false },
    recordings: 10,
    compliance: available ? { preferred: 5, acceptable: 3, temporary: 1, below_minimum: 1, not_assessable: 0, unavailable: 0, no_profile: 0, unassessed: 0 } : null,
    formats: [
      { codec: "flac", lossless: true, count: 6 },
      { codec: "mp3", lossless: false, count: 4 },
    ],
    options: { library_roots: [{ id: "r1", name: "Music" }], collections: [], locations: [], tier_kinds: [] },
  };
}

const ENTRY: HistoryEntry = {
  id: "h1",
  created_at: "2026-12-01T10:00:00Z",
  action: "asset_replaced",
  outcome: "ok",
  verified: true,
  count: 1,
  track_id: "t1",
  track_title: "Song",
  artist_name: "Ada",
  audio_file_id: "a",
  actor: { kind: "person" },
  origin: { kind: "flow" },
  before: { codec: "mp3", bitrate_kbps: 320 },
  after: { codec: "flac", lossless: true, bit_depth: 16, sample_rate_hz: 44100 },
  details: { reason: "upgrade" },
};

function wrap(children: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={client}>{children}</QueryClientProvider>);
}

const original = window.matchMedia;
function wide(on: boolean) {
  window.matchMedia = ((query: string) => ({ matches: on && query === "(min-width: 640px)", media: query, onchange: null, addEventListener() {}, removeEventListener() {}, addListener() {}, removeListener() {}, dispatchEvent: () => false })) as unknown as typeof window.matchMedia;
}

beforeAll(() => {
  Element.prototype.hasPointerCapture ??= () => false;
  Element.prototype.releasePointerCapture ??= () => undefined;
  Element.prototype.scrollIntoView ??= () => undefined;
});

beforeEach(() => {
  // jsdom doesn't play media.
  vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue(undefined);
  vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(() => undefined);
  vi.spyOn(HTMLMediaElement.prototype, "load").mockImplementation(() => undefined);
  search = new URLSearchParams();
  permissions = ["quality.use", "library.view", "library.stream"];
  for (const fn of Object.values(api)) fn.mockReset();
  api.jobs.mockResolvedValue({ items: [], next_cursor: null });
  replace.mockReset();
});

afterEach(() => {
  window.matchMedia = original;
});

describe("the Overview", () => {
  it("says which metrics aren’t available instead of showing zero", async () => {
    api.overview.mockResolvedValue(overview(false));
    wrap(<QualityHome />);
    expect(await screen.findByTestId("quality-metrics")).toBeInTheDocument();
    for (const key of METRIC_KEYS) expect(screen.getByTestId(`metric-${key}`)).toHaveTextContent("Not available");
    expect(screen.getAllByText("Audio analysis isn’t available on this server yet.").length).toBeGreaterThan(0);
    expect(screen.getByText(/Some parts of Sonara Quality aren’t available/)).toBeInTheDocument();
    expect(screen.queryByTestId("quality-compliance")).not.toBeInTheDocument();
    expect(screen.queryByText("0")).not.toBeInTheDocument();
  });

  it("shows numbers, links built pages and filters by format", async () => {
    api.overview.mockResolvedValue(overview(true));
    wrap(<QualityHome />);
    expect(await screen.findByTestId("metric-analyzed")).toHaveTextContent("3");
    expect(screen.getByText("30 % of 10 recordings")).toBeInTheDocument();
    const upgrades = screen.getByTestId("metric-active_upgrades").closest("a");
    expect(upgrades).toHaveAttribute("href", "/quality/history"); // Upgrade History is built
    expect(screen.getByText("Yours · 1 waiting for approval")).toBeInTheDocument();
    expect(screen.getByTestId("metric-integrity_failures").closest("a")).toHaveAttribute("href", "/quality/corrupted"); // QA built Corrupted recordings
    const compliance = within(screen.getByTestId("quality-compliance"));
    expect(compliance.getByText("Below minimum")).toBeInTheDocument();
    expect(compliance.getAllByText("50 %").length).toBeGreaterThan(0);
    await userEvent.click(within(screen.getByTestId("quality-formats")).getByRole("button", { name: /FLAC/ }));
    expect(replace).toHaveBeenCalledWith("/quality?codec=flac", { scroll: false });
    expect(api.overview).toHaveBeenCalledWith({});
  });

  it("reads its filters from the URL and clears them", async () => {
    search = new URLSearchParams("codec=mp3&library_root_id=r1");
    api.overview.mockResolvedValue(overview(true));
    wrap(<QualityHome />);
    await screen.findByTestId("metric-analyzed");
    expect(api.overview).toHaveBeenCalledWith({ codec: "mp3", library_root_id: "r1" });
    expect(screen.getByText(/match these filters/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /Clear filters/ }));
    expect(replace).toHaveBeenCalled();
  });
});

describe("the comparison table", () => {
  it("is a table with one column per asset from 640 px", () => {
    wide(true);
    render(<CompareTable assets={[asset("a"), asset("b", { codec: "mp3", lossless: false })]} />);
    const table = screen.getByTestId("compare-table");
    expect(within(table).getAllByRole("row")).toHaveLength(16); // the heading and fifteen dimensions
    expect(within(table).getByRole("columnheader", { name: /^B.*MP3 320 kbps$/ })).toBeInTheDocument();
    expect(within(table).getAllByText("(measured)").length).toBe(2); // file size, measured by storage
  });

  it("stacks a card per dimension on a phone, nothing to scroll sideways", () => {
    wide(false);
    render(<CompareTable assets={[asset("a"), asset("b")]} />);
    expect(screen.queryByTestId("compare-table")).not.toBeInTheDocument();
    const cards = screen.getByTestId("compare-cards");
    expect(within(cards).getAllByRole("heading", { level: 3 })).toHaveLength(15);
    expect(within(cards).getAllByText("Quality profiles aren’t available on this server yet")).toHaveLength(2);
  });
});

describe("listening", () => {
  it("switches with the arrow keys and digits, and says what loudness matching does", async () => {
    const assets = [asset("a", { gain: -4 }), asset("b", { codec: "mp3", lossless: false, gain: 0 }), asset("c", { gain: -1 })];
    render(<ComparePlayer comparison={comparison({ assets })} />);
    const radios = within(screen.getByRole("radiogroup", { name: "Asset to hear" })).getAllByRole("radio");
    expect(radios[0]).toHaveAttribute("aria-checked", "true");
    radios[0].focus();
    fireEvent.keyDown(radios[0], { key: "ArrowRight" });
    expect(radios[1]).toHaveAttribute("aria-checked", "true");
    expect(radios[1]).toHaveFocus();
    fireEvent.keyDown(radios[1], { key: "ArrowLeft" });
    fireEvent.keyDown(radios[0], { key: "ArrowLeft" }); // wraps around
    expect(radios[2]).toHaveAttribute("aria-checked", "true");
    fireEvent.keyDown(screen.getByTestId("compare-player"), { key: "1" });
    expect(radios[0]).toHaveAttribute("aria-checked", "true");
    fireEvent.keyDown(screen.getByTestId("compare-player"), { key: "9" }); // no ninth asset
    expect(radios[0]).toHaveAttribute("aria-checked", "true");
    expect(screen.getByTestId("compare-level-note")).toHaveTextContent("integrated loudness (-14.0 LUFS");
    expect(screen.getByRole("switch", { name: "Match loudness" })).toBeChecked();
  });

  it("can’t match loudness without a measurement of every asset", () => {
    render(<ComparePlayer comparison={comparison({ level_match_lufs: null, level_match_source: null, assets: [asset("a"), asset("b")] })} />);
    expect(screen.getByRole("switch", { name: "Match loudness" })).toBeDisabled();
    expect(screen.getByTestId("compare-level-note")).toHaveTextContent("Not available");
  });

  it("runs a blind test: hidden as X and Y, revealed after a choice", async () => {
    const user = userEvent.setup();
    render(<ComparePlayer comparison={comparison()} />);
    await user.click(screen.getByRole("switch", { name: "Blind test" }));
    expect(screen.queryByRole("radio", { name: /FLAC/ })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Start the blind test" }));
    const xy = within(screen.getByRole("radiogroup", { name: "Asset to hear" })).getAllByRole("radio");
    expect(xy.map((r) => r.textContent)).toEqual(["X", "Y"]); // nothing gives the assets away
    fireEvent.keyDown(screen.getByTestId("compare-player"), { key: "2" }); // digits don’t reveal anything either
    expect(screen.getByRole("button", { name: "Reveal" })).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "Can’t tell them apart" }));
    await user.click(screen.getByRole("button", { name: "Reveal" }));
    expect(screen.getByTestId("blind-reveal")).toHaveTextContent(/X was (A|B) \(.+\), Y was (A|B)/);
    expect(screen.getByTestId("blind-tally")).toHaveTextContent("After 1 round: A preferred 0×, B preferred 0×, no difference heard 1×.");
    await user.click(screen.getByRole("button", { name: "Next round" }));
    expect(screen.getByRole("button", { name: "Reveal" })).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "End the blind test" }));
    expect(screen.getByRole("button", { name: "Start the blind test" })).toBeInTheDocument();
  });
});

class FakeAudio {
  static made: FakeAudio[] = [];
  currentTime = 0;
  duration = 200;
  volume = 1;
  src = "";
  preload = "";
  crossOrigin: string | null = null;
  paused = true;
  play = vi.fn(async () => {
    this.paused = false;
  });
  pause = vi.fn(() => {
    this.paused = true;
  });
  load = vi.fn();
  addEventListener = vi.fn();
  removeAttribute = vi.fn();
  constructor() {
    FakeAudio.made.push(this);
  }
}

describe("the comparison’s audio", () => {
  it("plays one asset at a time, switching at the same moment of the music, level-matched", async () => {
    FakeAudio.made = [];
    vi.stubGlobal("Audio", FakeAudio);
    const assets = [asset("a", { gain: -6 }), { ...asset("b", { gain: 0 }), duration: { duration_ms: fact(201_500), leading_silence_ms: 1500 } }];
    const gains = { a: 0.5, b: 1 };
    const { result, unmount } = renderHook(() => useCompareAudio(assets, gains));
    await act(() => result.current.play());
    const [a] = FakeAudio.made;
    expect(a.src).toBe("/api/v1/audio-files/a/stream");
    expect(a.crossOrigin).toBe("anonymous");
    expect(a.volume).toBe(0.5); // no Web Audio in jsdom: the element's volume carries the gain
    expect(result.current.playing).toBe(true);
    a.currentTime = 30;
    act(() => result.current.switchTo(1));
    const b = FakeAudio.made[1];
    expect(b.currentTime).toBe(31.5); // the same moment: B has 1.5 s more silence first
    expect(a.pause).toHaveBeenCalled();
    expect(b.play).toHaveBeenCalled();
    expect(result.current.active).toBe(1);
    act(() => result.current.pause());
    expect(result.current.playing).toBe(false);
    unmount();
    expect(b.load).toHaveBeenCalled(); // streams released
    vi.unstubAllGlobals();
  });
});

describe("the comparison page", () => {
  it("says honestly when listening isn’t available and who may choose the preferred asset", () => {
    wrap(<CompareBody comparison={comparison({ playback: { available: false, reason: "not_built" } })} />);
    expect(screen.getByTestId("compare-listen-unavailable")).toHaveTextContent("isn’t available on this server yet");
    expect(screen.getByText("Choosing the asset that plays first isn’t available on this server yet.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Play this one first/ })).not.toBeInTheDocument();
  });

  it("lets a manager choose the asset that plays first through the preferred-asset endpoint", async () => {
    api.setPreferred.mockResolvedValue({});
    wrap(<CompareBody comparison={comparison({ playback: { available: false, reason: "no_permission" }, preference: { available: true, allowed: true } })} />);
    expect(screen.getByTestId("compare-listen-unavailable")).toHaveTextContent("Stream music");
    const buttons = screen.getAllByRole("button", { name: /Play this one first/ });
    await userEvent.click(buttons[1]);
    await waitFor(() => expect(api.setPreferred).toHaveBeenCalledWith("t1", "b"));
  });

  it("shows one asset’s details when there’s nothing to compare", () => {
    wide(true);
    wrap(<CompareBody comparison={comparison({ assets: [asset("a")] })} />);
    expect(screen.getByTestId("compare-single")).toBeInTheDocument();
    expect(screen.queryByTestId("compare-player")).not.toBeInTheDocument();
    expect(screen.getByTestId("compare-table")).toBeInTheDocument();
  });
});

describe("Upgrade History", () => {
  it("lists entries and exports what the filters show", async () => {
    search = new URLSearchParams("group=upgrades&verified=true");
    api.history.mockResolvedValue({ items: [ENTRY], next_cursor: null });
    wrap(<HistoryView />);
    const entry = await screen.findByTestId("quality-history-entry");
    expect(entry).toHaveTextContent("Asset replaced");
    expect(entry).toHaveTextContent("MP3 320 kbps → FLAC 16-bit / 44.1 kHz");
    expect(entry).toHaveTextContent("Someone, through a Sonara Flow workflow · upgrade");
    expect(within(entry).getByRole("link", { name: "Song — Ada" })).toHaveAttribute("href", "/tracks/t1");
    const [filters] = api.history.mock.calls[0] as [{ action: string[]; verified: boolean }];
    expect(filters.verified).toBe(true);
    expect(filters.action).toContain("asset_replaced");
    const csv = screen.getByRole("link", { name: /Export CSV/ });
    expect(csv.getAttribute("href")).toMatch(/^\/api\/v1\/quality\/history\/export\?format=csv&action=upgrade_requested.*&verified=true$/);
    expect(screen.getByRole("link", { name: /Export JSON/ }).getAttribute("href")).toContain("format=json");
    await userEvent.click(screen.getByRole("checkbox", { name: "Only what I did" }));
    expect(replace).toHaveBeenCalledWith("/quality?group=upgrades&verified=true&mine=true", { scroll: false });
    expect(await screen.findByTestId("quality-active-upgrades")).toHaveTextContent("No upgrade or rollback is running or waiting.");
  });

  it("keeps a deleted recording’s name", async () => {
    api.history.mockResolvedValue({ items: [{ ...ENTRY, track_id: null, actor: { kind: "sonara" }, origin: null }], next_cursor: null });
    wrap(<HistoryView />);
    const entry = await screen.findByTestId("quality-history-entry");
    expect(entry).toHaveTextContent("Song — Ada (no longer in the library)");
    expect(within(entry).queryByRole("link")).not.toBeInTheDocument();
    expect(entry).toHaveTextContent("Sonara");
  });
});

describe("a recording’s Quality section", () => {
  it("shows the history and the Compare assets action", async () => {
    api.trackHistory.mockResolvedValue({ items: [ENTRY], next_cursor: "more" });
    wrap(<QualitySection trackId="t1" title="Song" />);
    const section = screen.getByTestId("track-quality");
    expect(within(section).getByRole("link", { name: "Compare the assets of Song" })).toHaveAttribute("href", "/quality/compare?track=t1");
    expect(await within(section).findByTestId("track-quality-history")).toHaveTextContent("Asset replaced");
    expect(within(section).getByRole("link", { name: "All of this recording’s quality history" })).toHaveAttribute("href", "/quality/history?track=t1");
  });

  it("isn’t shown without quality.use", () => {
    permissions = ["library.view"];
    wrap(<QualitySection trackId="t1" title="Song" />);
    expect(screen.queryByTestId("track-quality")).not.toBeInTheDocument();
  });
});
