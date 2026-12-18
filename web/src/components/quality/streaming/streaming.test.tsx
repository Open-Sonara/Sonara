import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { Preferences } from "@/lib/api/types";
import type { OptimizationReport, TrackQualityStorage } from "@/lib/quality/streaming";
import type { QualityJob } from "@/lib/quality/types";

const streamingApi = vi.hoisted(() => ({ optimization: vi.fn(), preview: vi.fn(), trackStorage: vi.fn() }));
const jobsApi = vi.hoisted(() => ({ list: vi.fn(), get: vi.fn(), cancel: vi.fn(), pause: vi.fn(), resume: vi.fn(), confirm: vi.fn() }));
const me = vi.hoisted(() => ({ updatePreferences: vi.fn() }));
const auth = vi.hoisted(() => ({ permissions: [] as string[], preferences: null as Preferences | null, applyPreferences: vi.fn() }));
const toasts = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }));

vi.mock("sonner", () => ({ toast: toasts }));
vi.mock("@/lib/quality/streaming", async (importOriginal) => ({ ...(await importOriginal<typeof import("@/lib/quality/streaming")>()), qualityStreamingApi: streamingApi }));
vi.mock("@/lib/quality/api", async (importOriginal) => ({ ...(await importOriginal<typeof import("@/lib/quality/api")>()), qualityJobsApi: jobsApi }));
vi.mock("@/lib/api/endpoints", async (importOriginal) => ({ ...(await importOriginal<typeof import("@/lib/api/endpoints")>()), meApi: me }));
vi.mock("@/lib/auth/auth-provider", () => ({
  useCurrentUser: () => ({ id: "me", permissions: auth.permissions }),
  useAuth: () => ({ preferences: auth.preferences, applyPreferences: auth.applyPreferences }),
}));

import { PlaybackModeForm } from "@/components/settings/playback-mode";
import { Storage } from "@/components/quality/track/storage";
import { StorageOptimization } from "./storage-optimization";

function wrap(node: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  return render(<QueryClientProvider client={client}>{node}</QueryClientProvider>);
}

const REPORT: OptimizationReport = {
  estimated: true,
  notice: "Estimates from the library’s records and Sonara Storage’s prices; real savings can differ. Originals are never deleted here.",
  savings_bytes: 3 * 1024 * 1024,
  computed_at: "2026-12-04T12:00:00Z",
  items: [
    { kind: "obsolete_variants", label: "Obsolete streaming variants", count: 3, bytes: 3 * 1024 * 1024, savings_bytes: 3 * 1024 * 1024, available: true, unavailable_reason: null, action: { type: "preview", action: "remove_obsolete_variants" } },
    { kind: "suspected_lossy_sources", label: "Lossless files suspected of lossy origin", count: 2, bytes: 80 * 1024 * 1024, savings_bytes: null, available: true, unavailable_reason: null, action: { type: "link", href: "/quality/suspected-transcodes" } },
    { kind: "duplicate_encodings", label: "Duplicated encodings", count: 4, bytes: 1024, savings_bytes: 512, available: true, unavailable_reason: null, action: { type: "link", href: "/library/duplicates" }, groups: 2 },
    { kind: "archival", label: "Files that could move to archive storage", count: 0, bytes: 0, savings_bytes: null, available: false, unavailable_reason: "No cold or archive storage location is set up.", action: null },
  ],
};

function qualityJob(over: Partial<QualityJob>): QualityJob {
  return {
    id: "j1",
    kind: "optimize_preview",
    state: "queued",
    step: null,
    waiting_for: null,
    track_id: null,
    audio_file_id: null,
    candidate_id: null,
    created_by_id: "me",
    progress: null,
    params: { action: "remove_obsolete_variants" },
    result: {},
    error: null,
    attempts: 0,
    next_attempt_at: null,
    expires_at: null,
    created_at: "2026-12-04T12:00:00Z",
    started_at: null,
    finished_at: null,
    updated_at: "2026-12-04T12:00:00Z",
    ...over,
  };
}

beforeEach(() => {
  vi.clearAllMocks();
  auth.permissions = ["quality.use"];
  streamingApi.optimization.mockResolvedValue(REPORT);
  jobsApi.list.mockResolvedValue({ items: [], next_cursor: null });
});

describe("Storage optimization", () => {
  it("shows estimated savings, labelled so, and never a removal without the permissions", async () => {
    wrap(<StorageOptimization />);
    expect(await screen.findByText("About 3.0 MB")).toBeInTheDocument();
    expect(screen.getByText(/real savings can differ/)).toBeInTheDocument();
    const items = screen.getAllByTestId("optimization-item");
    expect(items).toHaveLength(4);
    expect(within(items[0]).getByText("About 3.0 MB (estimated)")).toBeInTheDocument();
    expect(within(items[0]).queryByRole("button", { name: "Preview removal" })).toBeNull();
    expect(within(items[0]).getByText(/needs the “Manage quality” and “Manage storage” permissions/)).toBeInTheDocument();
    // A large file is never assumed unnecessary; Suspected transcodes (QA) is built, so it's linked.
    expect(within(items[1]).getByText(/never assumed unnecessary/)).toBeInTheDocument();
    expect(within(items[1]).getByRole("link", { name: "Review in Suspected transcodes" })).toHaveAttribute("href", "/quality/suspected-transcodes");
    expect(within(items[2]).getByRole("link", { name: "Review in Duplicates" })).toHaveAttribute("href", "/library/duplicates");
    expect(within(items[2]).getByText("4 files in 2 groups · 1.0 KB")).toBeInTheDocument();
    expect(within(items[3]).getByText("No cold or archive storage location is set up.")).toBeInTheDocument();
    expect(jobsApi.list).not.toHaveBeenCalled();
  });

  it("shows what an item rests on, by place, and only a link where nothing can be removed safely", async () => {
    auth.permissions = ["quality.use", "quality.manage", "storage.manage"];
    streamingApi.optimization.mockResolvedValue({
      ...REPORT,
      items: [
        {
          kind: "nearly_full", label: "Storage that is nearly full", count: 1, bytes: 1024 * 1024, savings_bytes: null, available: true, unavailable_reason: null,
          action: { type: "link", href: "/settings/storage" },
          evidence: [{ label: "Full", value: 95, unit: "percent", name: "Attic" }],
        },
        {
          kind: "idle_copies", label: "Remote copies of songs nobody plays", count: 2, bytes: 2048, savings_bytes: null, available: true, unavailable_reason: null,
          action: { type: "link", href: "/settings/storage/rules" },
          evidence: [{ label: "Not played for", value: 365, unit: "days", name: null }],
          costs: { estimated: true, notice: "x", locations: [], totals: [{ currency: "EUR", storage_per_month: 2 }], not_priced: [] },
        },
        { kind: "busy_locations", label: "Storage with many requests", count: 0, bytes: 0, savings_bytes: null, available: true, unavailable_reason: null, action: null, evidence: [] },
      ],
    } satisfies OptimizationReport);
    wrap(<StorageOptimization />);
    const [full, idle, busy] = await screen.findAllByTestId("optimization-item");
    expect(within(full).getByText("1 place · 1.0 MB free")).toBeInTheDocument();
    expect(within(full).getByTestId("optimization-evidence")).toHaveTextContent("AtticFull95%");
    expect(within(full).getByRole("link", { name: "Open storage" })).toHaveAttribute("href", "/settings/storage");
    expect(within(idle).getByTestId("optimization-evidence")).toHaveTextContent("Not played for365 days");
    expect(within(idle).getByTestId("optimization-costs")).toHaveTextContent(/^These copies cost about/);
    expect(within(idle).getByText(/may be the only copy left/)).toBeInTheDocument();
    expect(within(busy).queryByTestId("optimization-evidence")).toBeNull();
    expect(screen.queryByRole("button", { name: /Preview removal|Remove/ })).toBeNull();
  });

  it("previews a removal, then removes only after confirming", async () => {
    auth.permissions = ["quality.use", "quality.manage", "storage.manage"];
    const ready = qualityJob({ state: "ready", result: { action: "remove_obsolete_variants", count: 3, bytes: 3 * 1024 * 1024, more: false, notice: "x" } });
    const run = qualityJob({ id: "j2", state: "completed", params: { action: "remove_obsolete_variants", confirmed: true }, result: { removed: 3, kept: 0, freed_bytes: 3 * 1024 * 1024 } });
    streamingApi.preview.mockResolvedValue({ job: qualityJob({}) });
    jobsApi.get.mockImplementation(async (id: string) => (id === "j2" ? run : ready));
    jobsApi.confirm.mockResolvedValue({ job: run });
    const user = userEvent.setup();
    wrap(<StorageOptimization />);
    const item = (await screen.findAllByTestId("optimization-item"))[0];
    await user.click(within(item).getByRole("button", { name: "Preview removal" }));
    expect(streamingApi.preview).toHaveBeenCalledWith("remove_obsolete_variants");
    expect(await within(item).findByText("Removes 3 stored variants (about 3.0 MB). Originals are never touched.")).toBeInTheDocument();
    expect(jobsApi.confirm).not.toHaveBeenCalled();
    await user.click(within(item).getByRole("button", { name: "Remove 3" }));
    const dialog = await screen.findByRole("alertdialog");
    expect(dialog).toHaveTextContent(/original files are never touched/);
    await user.click(within(dialog).getByRole("button", { name: "Remove" }));
    await waitFor(() => expect(jobsApi.confirm).toHaveBeenCalledWith("j1"));
    expect(await within(item).findByText("Removed 3 stored variants and freed 3.0 MB.")).toBeInTheDocument();
  });

  it("picks up a preview that's already ready", async () => {
    auth.permissions = ["quality.use", "quality.manage", "storage.manage"];
    const ready = qualityJob({ id: "j9", state: "ready", result: { action: "remove_obsolete_variants", count: 1, bytes: 1024, more: false, notice: "x" } });
    jobsApi.list.mockResolvedValue({ items: [ready], next_cursor: null });
    jobsApi.get.mockResolvedValue(ready);
    wrap(<StorageOptimization />);
    expect(await screen.findByText("Removes 1 stored variant (about 1.0 KB). Originals are never touched.")).toBeInTheDocument();
    expect(jobsApi.list).toHaveBeenCalledWith({ kind: "optimize_preview", active: true });
  });
});

describe("the track's storage and playback", () => {
  it("shows where each asset is, its variants and what plays where", async () => {
    const storage: TrackQualityStorage = {
      track_id: "t1",
      mode: "balanced",
      alternate_assets: true,
      variants_enabled: true,
      plays: { local: "a1", remote: "a2", local_fallback: false, remote_fallback: true },
      assets: [
        {
          audio_file_id: "a1",
          status: "present",
          preferred: true,
          codec: "flac",
          lossless: true,
          bitrate_kbps: 2800,
          sample_rate_hz: 96_000,
          bit_depth: 24,
          size_bytes: 2048,
          copies: [{ role: "primary", state: "present", kind: "library", location: null, tier: null, playback_allowed: true, protected: false }],
          variants: [{ profile_key: "opus160", label: "Opus 160", codec: "opus", bitrate_kbps: 160, state: "present", current: true, origin: "request", size_bytes: 10, stored: "server", remote_copies: 0 }],
        },
        { audio_file_id: "a2", status: "present", preferred: false, codec: "mp3", lossless: false, bitrate_kbps: 320, sample_rate_hz: 44_100, bit_depth: null, size_bytes: 1024, copies: [], variants: [] },
      ],
    };
    streamingApi.trackStorage.mockResolvedValue(storage);
    expect(Storage.available).toBe(true);
    const Part = Storage.Component;
    wrap(<Part trackId="t1" title="Song" />);
    expect(await screen.findByTestId("plays-local")).toHaveTextContent("FLAC 24/96 (the preferred version)");
    expect(screen.getByTestId("plays-remote")).toHaveTextContent("MP3 320 kbps (another version: the preferred one can’t be reached)");
    expect(screen.getByText(/^Balanced/)).toBeInTheDocument();
    const assets = screen.getAllByTestId("storage-asset");
    expect(within(assets[0]).getByText("Library folder")).toBeInTheDocument();
    expect(within(assets[0]).getByText("Opus 160 · on this server")).toBeInTheDocument();
    expect(within(assets[1]).getByText(/remote streams are transcoded as they play/)).toBeInTheDocument();
    expect(streamingApi.trackStorage).toHaveBeenCalledWith("t1");
  });
});

describe("the playback quality mode", () => {
  const prefs = (playback: Record<string, unknown>): Preferences => ({
    theme: "system",
    accent_color: null,
    streaming_quality: "original",
    custom_bitrate_kbps: null,
    preferences: { playback, other: true },
  });

  it("saves the mode into the playback preferences, keeping the sound settings", async () => {
    auth.preferences = prefs({ crossfade_s: 3 });
    me.updatePreferences.mockImplementation(async (body: Preferences) => body);
    const user = userEvent.setup();
    wrap(<PlaybackModeForm preferences={auth.preferences} />);
    expect(screen.getByRole("radio", { name: /^Custom/ })).toBeChecked();
    expect(screen.getByTestId("adaptive-not-built")).toHaveTextContent(/isn’t built/);
    await user.click(screen.getByRole("radio", { name: /^Automatic/ }));
    await user.click(screen.getByRole("switch", { name: /Play another version/ }));
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(me.updatePreferences).toHaveBeenCalledTimes(1));
    expect(me.updatePreferences.mock.calls[0][0].preferences).toEqual({ other: true, playback: { crossfade_s: 3, quality_mode: "automatic", alternate_assets: false } });
  });

  it("turns the other-version switch off in Original quality only", async () => {
    auth.preferences = prefs({ quality_mode: "original", alternate_assets: true });
    wrap(<PlaybackModeForm preferences={auth.preferences} />);
    expect(screen.getByRole("radio", { name: /^Original quality only/ })).toBeChecked();
    const toggle = screen.getByRole("switch", { name: /Play another version/ });
    expect(toggle).toBeDisabled();
    expect(toggle).not.toBeChecked();
    expect(screen.getByRole("button", { name: "Save" })).toBeDisabled();
  });
});
