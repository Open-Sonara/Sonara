import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { TooltipProvider } from "@/components/ui/tooltip";
import { ApiError } from "@/lib/api/errors";
import type { Mix, SnapshotWithItems } from "@/lib/timemachine/mixes";
import { initialPlayerData, usePlayerStore } from "@/stores/player-store";
import { tmItem, tmReference } from "../shared/test-fixtures";
import { MixGenerator } from "./generator";
import { MixPage } from "./mix-page";
import { SoundtracksPage } from "./soundtracks-page";

let search = new URLSearchParams();
let permissions = ["library.stream", "playlists.create"];
const { router, mixes, tm } = vi.hoisted(() => ({
  router: { push: vi.fn(), replace: vi.fn() },
  mixes: { generate: vi.fn(), get: vi.fn(), snapshots: vi.fn(), snapshot: vi.fn(), regenerate: vi.fn(), update: vi.fn(), remove: vi.fn(), save: vi.fn(), list: vi.fn(), presets: vi.fn(), makePreset: vi.fn() },
  tm: { periods: vi.fn(), resolve: vi.fn(), jobs: vi.fn() },
}));
vi.mock("next/navigation", () => ({ useRouter: () => router, usePathname: () => "/time-machine/soundtracks", useSearchParams: () => search }));
vi.mock("sonner", () => ({ toast: { success: vi.fn(), error: vi.fn(), info: vi.fn() } }));
vi.mock("@/lib/auth/auth-provider", () => ({ useCurrentUser: () => ({ id: "me", permissions }), useAuth: () => ({ user: { id: "me", permissions } }) }));
vi.mock("@/lib/library/play", async (original) => ({ ...(await original<typeof import("@/lib/library/play")>()), playTracks: vi.fn(() => true) }));
vi.mock("@/components/library/like-button", () => ({ LikeButton: () => null }));
vi.mock("@/components/library/track-menu", () => ({ AddToPlaylistSub: () => null, TrackMenuItems: () => null, AddToPlaylistItems: () => null }));
vi.mock("@/components/modules/module-action-items", () => ({ ModuleActionItems: () => null }));
vi.mock("@/lib/timemachine/mixes", async (original) => {
  const actual = await original<typeof import("@/lib/timemachine/mixes")>();
  return { ...actual, mixesApi: mixes };
});
vi.mock("@/lib/timemachine/api", async (original) => {
  const actual = await original<typeof import("@/lib/timemachine/api")>();
  return { ...actual, timeMachineApi: { ...actual.timeMachineApi, ...tm } };
});

function wrap(node: ReactNode) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <TooltipProvider>{node}</TooltipProvider>
    </QueryClientProvider>,
  );
}

const snapshot = (over: Partial<SnapshotWithItems> = {}): SnapshotWithItems => ({
  id: "s1",
  mix_id: "m1",
  number: 2,
  generated_at: "2026-12-01T10:00:00Z",
  config: { strategy: "most_played", periods: ["year:2019"] },
  seed: "424242",
  algorithm_version: 1,
  data_version: 3,
  coverage: { state: "partial", periods: [{ spec: "year:2019", label: "2019", start_day: "2019-01-01", end_day: "2019-12-31", state: "partial", warnings: ["source_gap"] }], warnings: [{ code: "source_gap", message: "Your history has a gap in March." }], notes: ["Suggestions weren’t available."] },
  counts: { entries: 2, references: 1 },
  saved_playlist_id: null,
  items: [tmItem(0, { evidence: { kinds: ["played"], plays: 9, reason_label: "Among your most played then" } }), tmReference(1, "not_imported")],
  total: 2,
  hidden: 0,
  ...over,
});
const mix = (over: Partial<Mix> = {}): Mix => ({
  id: "m1",
  name: "The sound of 2019",
  strategy: "most_played",
  config: { strategy: "most_played", periods: ["year:2019"] },
  seed: "424242",
  periods: ["year:2019"],
  origin: "user",
  preset: null,
  dynamic: false,
  refresh: null,
  playlist_id: null,
  algorithm_version: 1,
  outdated: false,
  created_at: "2026-11-01T10:00:00Z",
  updated_at: "2026-12-01T10:00:00Z",
  snapshots: 2,
  latest: null,
  ...over,
});

beforeEach(() => {
  search = new URLSearchParams();
  permissions = ["library.stream", "playlists.create"];
  for (const fn of [...Object.values(mixes), ...Object.values(tm), ...Object.values(router)]) fn.mockReset();
  usePlayerStore.setState({ ...initialPlayerData });
  tm.periods.mockResolvedValue({ first_day: "2019-01-01", last_day: "2026-12-12", today: "2026-12-13", years: [], sources: [], pending: false, extra: {}, presets: [] });
  tm.resolve.mockResolvedValue({ items: [] });
  tm.jobs.mockResolvedValue({ items: [], next_cursor: null });
  mixes.snapshots.mockResolvedValue({ items: [snapshot(), snapshot({ number: 1, generated_at: "2026-11-01T10:00:00Z" })] });
});

describe("Soundtrack generator", () => {
  it("checks the settings before asking, then makes the soundtrack and opens it", async () => {
    search = new URLSearchParams("period=year:2019");
    mixes.generate.mockResolvedValue({ mix: mix(), snapshot: snapshot() });
    const user = userEvent.setup();
    wrap(<MixGenerator />);
    await user.click(await screen.findByTestId("mix-strategy-artist_journey"));
    await user.click(screen.getByTestId("mix-generate"));
    expect(await screen.findByTestId("mix-errors")).toHaveTextContent("Choose an artist.");
    expect(mixes.generate).not.toHaveBeenCalled();
    await user.click(screen.getByTestId("mix-strategy-deep_cuts"));
    fireEvent.change(screen.getByTestId("mix-max-tracks"), { target: { value: "25" } });
    await user.click(screen.getByText("More options"));
    await user.click(screen.getByTestId("mix-recommendations"));
    await user.type(screen.getByTestId("mix-seed"), "77");
    await user.click(screen.getByTestId("mix-generate"));
    await waitFor(() => expect(mixes.generate).toHaveBeenCalledWith({ strategy: "deep_cuts", periods: ["year:2019"], max_tracks: 25, include_recommendations: true, recommendation_mode: "era_discovery", seed: "77" }));
    expect(router.push).toHaveBeenCalledWith("/time-machine/soundtracks/m1");
  });

  it("shows the API's field errors and opens a soundtrack made in the background", async () => {
    mixes.generate.mockRejectedValueOnce(new ApiError({ status: 422, code: "validation_error", message: "Invalid", details: { fields: { "body.periods": ["no such era"] } } }));
    mixes.generate.mockResolvedValueOnce({ job: { id: "j1", kind: "mix", status: "queued", params: { mix_id: "m9" }, result: {} } });
    const user = userEvent.setup();
    wrap(<MixGenerator />);
    await user.click(await screen.findByTestId("mix-generate"));
    expect(await screen.findByTestId("mix-errors")).toHaveTextContent("no such era");
    await user.click(screen.getByTestId("mix-generate"));
    await waitFor(() => expect(router.push).toHaveBeenCalledWith("/time-machine/soundtracks/m9"));
  });
});

describe("Soundtrack page", () => {
  it("shows the snapshot with its seed, coverage and evidence, and makes it again with the same seed", async () => {
    mixes.get.mockResolvedValue({ mix: mix(), snapshot: snapshot() });
    mixes.regenerate.mockResolvedValue({ mix: mix(), snapshot: snapshot({ number: 3 }) });
    const user = userEvent.setup();
    wrap(<MixPage id="m1" />);
    expect(await screen.findByTestId("mix-snapshot-meta")).toHaveTextContent("seed 424242 · 2 entries · 1 can’t be played now");
    expect(screen.getByTestId("mix-coverage")).toHaveTextContent("Your history has a gap in March.");
    expect(screen.getByTestId("mix-coverage")).toHaveTextContent("Suggestions weren’t available.");
    expect(screen.getByText(/Among your most played then/)).toBeInTheDocument();
    await user.click(screen.getByTestId("mix-regenerate-same"));
    await waitFor(() => expect(mixes.regenerate).toHaveBeenCalledWith("m1", "424242"));
    await user.click(screen.getByTestId("mix-regenerate"));
    await waitFor(() => expect(mixes.regenerate).toHaveBeenLastCalledWith("m1", null));
  });

  it("saves a snapshot as a playlist and lists what was left out", async () => {
    mixes.get.mockResolvedValue({ mix: mix(), snapshot: snapshot() });
    mixes.save.mockResolvedValue({ playlist_id: "pl1", added: 1, unmatched: 0, hidden: 0, skipped: [{ position: 1, recording_key: "s:1", title: "Gone 1", artist: "Someone 1", reason: "not_in_library" }] });
    const user = userEvent.setup();
    wrap(<MixPage id="m1" />);
    await user.click(await screen.findByTestId("timemachine-save-playlist"));
    await user.click(screen.getByTestId("timemachine-save-submit"));
    const report = await screen.findByTestId("mix-save-report");
    expect(mixes.save).toHaveBeenCalledWith("m1", { snapshot: 2, name: "The sound of 2019" });
    expect(report).toHaveTextContent("1 track added, 1 recording left out.");
    expect(within(report).getByText(/Not in your library, and Sonara knows no reference recording/)).toBeInTheDocument();
  });

  it("shows a soundtrack being made in the background", async () => {
    mixes.get.mockResolvedValue({ mix: mix({ snapshots: 0 }), snapshot: null });
    tm.jobs.mockResolvedValue({ items: [{ id: "j1", kind: "mix", status: "running", params: { mix_id: "m1" }, result: {}, progress: {}, step: "generating", waiting_for: null }], next_cursor: null });
    wrap(<MixPage id="m1" />);
    expect(await screen.findByTestId("mix-job")).toHaveTextContent("Making this soundtrack: running");
    expect(screen.queryByText("Nothing made yet")).toBeNull();
  });
});

describe("Soundtracks list", () => {
  it("lists soundtracks and makes an official playlist", async () => {
    mixes.list.mockResolvedValue({ items: [mix({ latest: snapshot(), dynamic: true, refresh: "weekly" })], next_cursor: null });
    mixes.presets.mockResolvedValue({
      items: [
        { key: "on_this_day", name: "On This Day", description: "Every day.", refresh: "daily", strategy: "on_this_day", available: true, reason: null, mix_id: null, playlist_id: null, dynamic: false },
        { key: "ten_years_ago", name: "Ten years ago", description: "A decade back.", refresh: "weekly", strategy: "most_played", available: false, reason: "Your history doesn’t reach ten years back.", mix_id: null, playlist_id: null, dynamic: false },
      ],
    });
    mixes.makePreset.mockResolvedValue({ mix: mix({ id: "m5", name: "On This Day" }), snapshot: null });
    const user = userEvent.setup();
    wrap(<SoundtracksPage />);
    const row = await screen.findByTestId("mix-row");
    expect(row).toHaveTextContent("Updated every week");
    const presets = await screen.findAllByTestId("preset");
    expect(presets[1]).toHaveTextContent("Your history doesn’t reach ten years back.");
    await user.click(within(presets[0]).getByTestId("preset-make"));
    await waitFor(() => expect(mixes.makePreset).toHaveBeenCalledWith("on_this_day", true));
    expect(router.push).toHaveBeenCalledWith("/time-machine/soundtracks/m5");
  });
});
